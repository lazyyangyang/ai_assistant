import hashlib
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

from app.config import Settings, get_settings
from app.database import async_session_factory
from app.deps import bearer_scheme, get_current_user
from app.models.attachment import Attachment, AttachmentChunk, AttachmentJob, AttachmentSegment, AttachmentUpload, ChatMessageAttachment
from app.schemas import AttachmentCapabilities, AttachmentFormat, AttachmentInfo, UploadInfo, UploadInit
from app.services.attachments import uploads
from app.services.attachments.uploads import UploadError
from app.services.sqlite_errors import is_sqlite_busy
from app.services.interview_preparation import material_linked
from app.services.interview_preparation import installed as interviews_installed
from app.models.chat import ChatSession, ChatMessage
from app.models.interview import InterviewSnapshot, InterviewMaterial
from app.models.interview_index import InterviewIndex, InterviewIndexChunk
from app.services.interview_index import installed as indexes_installed


class AttachmentRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except UploadError as exc:
                error = exc
            except RequestValidationError:
                error = UploadError(422, "INVALID_FILE", "附件请求参数无效")
            except OSError:
                error = UploadError(503, "RESOURCE_UNAVAILABLE", "附件存储暂不可用")
            except OperationalError as exc:
                if not is_sqlite_busy(exc):
                    raise
                error = UploadError(503, "RESOURCE_UNAVAILABLE", "附件数据库繁忙")
            return JSONResponse(status_code=error.status, content={
                "code": error.code, "message": error.message, "retryable": error.status in (429, 503),
                "details": error.details, "request_id": uuid.uuid4().hex,
            })
        return handle


async def attachment_user_id(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)) -> str:
    # Uploads open their own transactions. Release the auth connection before reading the body.
    async with async_session_factory() as db:
        user = await get_current_user(credentials, db)
        return user.id


router = APIRouter(prefix="/api/attachments", tags=["attachments"], route_class=AttachmentRoute,
                   dependencies=[Depends(attachment_user_id)])


@router.get("/capabilities", response_model=AttachmentCapabilities)
async def capabilities(settings: Settings = Depends(get_settings)):
    enabled = (settings.chat_attachments_enabled
               and settings.attachment_context_tokens > settings.attachment_output_tokens
               and settings.attachment_verified_model == settings.openai_model
               and settings.attachment_verified_base_url.rstrip("/") == settings.openai_base_url.rstrip("/"))
    formats = []
    for extension in ("txt", "md", "pdf", "docx", "doc", "png", "jpg", "jpeg", "webp"):
        if not settings.chat_attachments_enabled:
            reason = "聊天附件功能已关闭"
        elif extension == "doc" and not settings.attachment_doc_image:
            reason = "尚未配置已验收的 DOC 转换镜像"
        elif extension in uploads.MEDIA_TYPES:
            reason = None if enabled else "当前模型的附件上下文容量尚未核验"
        else:
            reason = "当前版本尚未支持此格式"
        formats.append(AttachmentFormat(extension=extension, enabled=reason is None, reason=reason))
    return AttachmentCapabilities(enabled=enabled, formats=formats, limits=settings.attachment_limits,
                                  parse_modes=["text"] if settings.chat_attachments_enabled else [],
                                  context_modes=["full_text"] if enabled else [])


def upload_settings(settings: Settings = Depends(get_settings)):
    if not settings.chat_attachments_enabled:
        raise UploadError(503, "RESOURCE_UNAVAILABLE", "聊天附件功能已关闭")
    return settings


@router.post("/uploads", response_model=UploadInfo, status_code=201)
async def initialize(body: UploadInit, uid: str = Depends(attachment_user_id),
                     settings: Settings = Depends(upload_settings)):
    return await uploads.initialize(uid, body, settings)


@router.get("/uploads/{upload_id}", response_model=UploadInfo)
async def status(upload_id: str, uid: str = Depends(attachment_user_id)):
    async with uploads.transaction(write=False) as db:
        upload, _ = await uploads.owned(db, uid, upload_id)
        uploads.check_state(upload, {"uploading", "verifying", "uploaded", "canceled", "failed"})
        return await uploads.info(db, upload)


@router.get("/uploads", response_model=list[UploadInfo])
async def resumable_uploads(uid: str = Depends(attachment_user_id)):
    async with uploads.transaction(write=False) as db:
        rows = (await db.scalars(select(AttachmentUpload).where(
            AttachmentUpload.user_id == uid, AttachmentUpload.state == "uploading",
            AttachmentUpload.expires_at > int(time.time())).order_by(AttachmentUpload.created_at))).all()
        return [await uploads.info(db, upload) for upload in rows]


@router.put("/uploads/{upload_id}/chunks/{index}", response_model=UploadInfo)
async def put_chunk(upload_id: str, index: int, request: Request, uid: str = Depends(attachment_user_id),
                    settings: Settings = Depends(upload_settings)):
    async with uploads.transaction(write=False) as db:
        upload, attachment = await uploads.owned(db, uid, upload_id)
        uploads.check_state(upload, {"uploading"})
        if not 0 <= index < upload.chunk_count:
            raise UploadError(422, "INVALID_FILE", "分片序号无效")
        size = min(upload.chunk_size, attachment.size_bytes - index * upload.chunk_size)
    if request.headers.get("content-type", "").partition(";")[0].lower() != "application/octet-stream":
        raise UploadError(415, "UNSUPPORTED_FORMAT", "分片必须为二进制")
    expected = request.headers.get("x-chunk-sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise UploadError(422, "INVALID_FILE", "缺少有效的分片哈希")
    store = uploads.storage(settings)
    store.check_capacity(size)
    digest = hashlib.sha256()
    received = 0
    fd, name = tempfile.mkstemp(dir=store.root, suffix=".staging")
    temporary = Path(name)
    try:
        async with anyio.wrap_file(os.fdopen(fd, "wb")) as stream:
            async for block in request.stream():
                received += len(block)
                if received > size:
                    raise UploadError(413, "SIZE_EXCEEDED", "分片超长")
                digest.update(block)
                await stream.write(block)
            if received != size or digest.hexdigest() != expected:
                raise UploadError(422, "HASH_MISMATCH", "分片长度或哈希不符")
            await stream.flush()
            await anyio.to_thread.run_sync(os.fsync, stream.wrapped.fileno())
        async with uploads.transaction() as db:
            upload, _ = await uploads.owned(db, uid, upload_id)
            uploads.check_state(upload, {"uploading"})
            prior = await db.scalar(select(AttachmentChunk).where(
                AttachmentChunk.upload_id == upload.id, AttachmentChunk.ordinal == index))
            if prior and prior.sha256 != expected:
                raise UploadError(409, "STATE_CONFLICT", "该序号已提交其他内容")
            if not prior:
                key = store.publish_staged_chunk(temporary, upload.attachment_id, index)
                db.add(AttachmentChunk(upload_id=upload.id, ordinal=index, size_bytes=size,
                                       sha256=expected, storage_key=key))
            return await uploads.info(db, upload)
    finally:
        temporary.unlink(missing_ok=True)


@router.post("/uploads/{upload_id}/complete", status_code=202, response_model=UploadInfo,
             dependencies=[Depends(upload_settings)])
async def complete(upload_id: str, uid: str = Depends(attachment_user_id)):
    return await uploads.complete(uid, upload_id)


@router.delete("/uploads/{upload_id}", status_code=204)
async def cancel(upload_id: str, uid: str = Depends(attachment_user_id), settings: Settings = Depends(get_settings)):
    attachment_id = await uploads.cancel(uid, upload_id)
    await anyio.to_thread.run_sync(uploads.storage(settings).discard_chunks, attachment_id)
    return Response(status_code=204)


async def owned_attachment(db, user_id, attachment_id):
    record = await db.scalar(select(Attachment).where(Attachment.id == attachment_id,
        Attachment.user_id == user_id, Attachment.deleted_at.is_(None)))
    if record is None:
        raise UploadError(404, "NOT_FOUND", "附件不存在")
    return record


@router.get("/{attachment_id}", response_model=AttachmentInfo)
async def metadata(attachment_id: str, uid: str = Depends(attachment_user_id)):
    async with uploads.transaction(write=False) as db:
        a = await owned_attachment(db, uid, attachment_id)
        actions = []
        if a.upload_status == "uploaded":
            actions.append("download")
            if a.parse_status == "failed":
                actions.append("retry")
            if a.parse_status not in ("queued", "processing") and not await linked(db, a.id):
                actions.append("delete")
        if a.parse_status in ("ready", "partial"):
            actions.append("preview")
        return AttachmentInfo(id=a.id, filename=a.filename, size_bytes=a.size_bytes,
            upload_status=a.upload_status, parse_status=a.parse_status, result_version=a.result_version,
            warnings=a.warnings, coverage=a.coverage, pages=a.coverage.get("pages"),
            failure_reason=a.warnings[0] if "failed" in (a.parse_status, a.upload_status) and a.warnings else None,
            allowed_actions=actions)


@router.get("/{attachment_id}/preview")
async def preview(attachment_id: str, cursor: int = Query(0, ge=0), uid: str = Depends(attachment_user_id)):
    async with uploads.transaction(write=False) as db:
        a = await owned_attachment(db, uid, attachment_id)
        if a.parse_status not in ("ready", "partial"):
            raise UploadError(409, "STATE_CONFLICT", "当前没有可预览的文本")
        rows = (await db.scalars(select(AttachmentSegment).where(AttachmentSegment.attachment_id == a.id,
            AttachmentSegment.result_version == a.result_version, AttachmentSegment.ordinal >= cursor)
            .order_by(AttachmentSegment.ordinal).limit(11))).all()
        return {"result_version": a.result_version, "next_cursor": rows[10].ordinal if len(rows) > 10 else None,
                "segments": [dict(ordinal=r.ordinal, page=r.page, section=r.section, text=r.text) for r in rows[:10]]}

async def linked(db, attachment_id):
    return (await db.scalar(select(ChatMessageAttachment.id).where(
        ChatMessageAttachment.attachment_id == attachment_id).limit(1)) or await material_linked(db, attachment_id))


@router.get("/{attachment_id}/sessions")
async def associated_sessions(attachment_id: str, response: Response, uid: str = Depends(attachment_user_id)):
    response.headers["Cache-Control"] = "no-store"
    async with uploads.transaction(write=False) as db:
        await owned_attachment(db, uid, attachment_id)
        session_ids = set(await db.scalars(select(ChatMessage.session_id).join(
            ChatMessageAttachment, ChatMessageAttachment.message_id == ChatMessage.id).where(
                ChatMessageAttachment.attachment_id == attachment_id)))
        if await interviews_installed(db):
            session_ids.update(await db.scalars(select(InterviewSnapshot.session_id).join(
                InterviewMaterial, InterviewMaterial.snapshot_id == InterviewSnapshot.id).where(
                    InterviewMaterial.attachment_id == attachment_id, InterviewSnapshot.user_id == uid)))
        rows = await db.scalars(select(ChatSession).where(ChatSession.id.in_(session_ids), ChatSession.user_id == uid)
                                .order_by(ChatSession.created_at.desc()))
        return [{"id": s.id, "title": s.title, "agent_type": s.agent_type.value} for s in rows]


@router.get("/{attachment_id}/download")
async def download(attachment_id: str, uid: str = Depends(attachment_user_id), settings: Settings = Depends(get_settings)):
    async with uploads.transaction(write=False) as db:
        a = await owned_attachment(db, uid, attachment_id)
        if a.upload_status != "uploaded" or not a.storage_key:
            raise UploadError(409, "STATE_CONFLICT", "附件原件尚不可用")
        path = uploads.storage(settings).original(a.id)
        if not path.is_file():
            raise UploadError(503, "RESOURCE_UNAVAILABLE", "附件原件暂不可用")
        return FileResponse(path, filename=Path(a.filename.replace(chr(92), "/")).name or "attachment",
            media_type="application/octet-stream", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/{attachment_id}/retry", status_code=202, dependencies=[Depends(upload_settings)])
async def retry_parse(attachment_id: str, uid: str = Depends(attachment_user_id)):
    async with uploads.transaction() as db:
        a = await owned_attachment(db, uid, attachment_id)
        if a.upload_status != "uploaded" or a.parse_status != "failed":
            raise UploadError(409, "STATE_CONFLICT", "仅解析失败的已上传附件可以重试")
        upload = (await db.scalars(select(AttachmentUpload).where(AttachmentUpload.attachment_id == a.id))).one()
        upload.version += 1
        a.parse_status = "queued"
        a.warnings = []
        db.add(AttachmentJob(attachment_id=a.id, kind="parse", generation=upload.version, status="queued", attempt=0))
        return {"generation": upload.version}


@router.delete("/{attachment_id}", status_code=204)
async def delete_attachment(attachment_id: str, uid: str = Depends(attachment_user_id),
                            settings: Settings = Depends(get_settings)):
    async with uploads.transaction() as db:
        a = await owned_attachment(db, uid, attachment_id)
        if a.upload_status != "uploaded" or a.parse_status in ("queued", "processing") or await linked(db, a.id):
            raise UploadError(409, "STATE_CONFLICT", "附件正在处理或已被聊天引用")
        if await indexes_installed(db):
            builds = select(InterviewIndex.id).where(InterviewIndex.attachment_id == a.id)
            await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id.in_(builds)))
            await db.execute(delete(InterviewIndex).where(InterviewIndex.attachment_id == a.id))
        upload = (await db.scalars(select(AttachmentUpload).where(AttachmentUpload.attachment_id == a.id))).one()
        upload.state = a.upload_status = "expired"
        a.deleted_at = int(time.time())
        a.storage_key = None
        await db.execute(delete(AttachmentSegment).where(AttachmentSegment.attachment_id == a.id))
    # The committed tombstone lets maintenance finish interrupted disk cleanup.
    uploads.storage(settings).original(attachment_id).unlink(missing_ok=True)
    return Response(status_code=204)
