"""Short SQLite upload transactions. Request bodies are staged before publication."""
import time
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select, text, update

from app.database import async_session_factory
from app.models.attachment import Attachment, AttachmentChunk, AttachmentJob, AttachmentUpload
from app.schemas import UploadInfo
from app.services.attachments.storage import AttachmentStorage


MEDIA_TYPES = {
    "doc": "application/msword",
    "txt": "text/plain", "md": "text/markdown", "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class UploadError(Exception):
    def __init__(self, status, code, message, **details):
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def storage(settings):
    return AttachmentStorage(Path(settings.attachment_storage_root), settings.attachment_min_free_bytes)


@asynccontextmanager
async def transaction(write=True):
    async with async_session_factory() as db, db.begin():
        if write:
            if db.get_bind().dialect.name != "sqlite":
                raise UploadError(503, "RESOURCE_UNAVAILABLE", "当前上传事务仅支持 SQLite")
            await db.execute(text("BEGIN IMMEDIATE"))
        yield db


async def owned(db, uid, upload_id):
    row = (await db.execute(select(AttachmentUpload, Attachment).join(
        Attachment, Attachment.id == AttachmentUpload.attachment_id
    ).where(AttachmentUpload.id == upload_id, AttachmentUpload.user_id == uid,
            Attachment.user_id == uid))).one_or_none()
    if row is None:
        raise UploadError(404, "NOT_FOUND", "上传不存在")
    return row


def check_state(upload, allowed):
    if upload.state == "expired" or (upload.state == "uploading" and upload.expires_at <= time.time()):
        raise UploadError(410, "UPLOAD_EXPIRED", "上传已过期")
    if upload.state not in allowed:
        raise UploadError(409, "STATE_CONFLICT", "当前状态不允许此操作")


async def info(db, upload):
    attachment = await db.get(Attachment, upload.attachment_id)
    rows = (await db.execute(select(AttachmentChunk.ordinal, AttachmentChunk.size_bytes)
        .where(AttachmentChunk.upload_id == upload.id).order_by(AttachmentChunk.ordinal))).all()
    return UploadInfo(upload_id=upload.id, attachment_id=upload.attachment_id,
                      failure_code=attachment.warnings[0] if upload.state == "failed" and attachment.warnings else None,
                      filename=attachment.filename, size_bytes=attachment.size_bytes, sha256=attachment.sha256,
                      chunk_size=upload.chunk_size, chunk_count=upload.chunk_count,
                      expires_at=upload.expires_at, state=upload.state,
                      confirmed_indices=[r.ordinal for r in rows], confirmed_bytes=sum(r.size_bytes for r in rows))


async def initialize(uid, body, settings):
    limits = settings.attachment_limits
    now = int(time.time())
    async with transaction() as db:
        prior = await db.scalar(select(AttachmentUpload).where(
            AttachmentUpload.user_id == uid, AttachmentUpload.client_upload_id == body.client_upload_id))
        if prior:
            attachment = await db.get(Attachment, prior.attachment_id)
            if (attachment.filename, attachment.size_bytes, attachment.sha256, prior.declared_media_type) != (
                    body.filename, body.size_bytes, body.sha256, body.declared_media_type):
                raise UploadError(409, "STATE_CONFLICT", "上传请求编号已用于其他文件")
            check_state(prior, {"uploading", "verifying", "uploaded"})
            return await info(db, prior)
        extension = Path(body.filename).suffix.lower()[1:]
        media = body.declared_media_type.partition(";")[0].strip().lower()
        accepted = {"", "application/octet-stream", MEDIA_TYPES.get(extension)}
        if extension == "md":
            accepted.update({"text/plain", "text/x-markdown"})
        if extension not in MEDIA_TYPES or media not in accepted or (extension == "doc" and not settings.attachment_doc_image):
            raise UploadError(415, "UNSUPPORTED_FORMAT", "文件格式或声明类型不支持")
        if body.size_bytes > limits.document_bytes:
            raise UploadError(413, "SIZE_EXCEEDED", "文件超过大小限制")
        active = or_(AttachmentUpload.state == "verifying", and_(
            AttachmentUpload.state == "uploading", AttachmentUpload.expires_at > now))
        count, reserved = (await db.execute(select(func.count(), func.sum(AttachmentUpload.reserved_bytes))
            .where(active, AttachmentUpload.user_id == uid))).one()
        if count >= limits.active_uploads_per_user:
            raise UploadError(429, "RATE_LIMITED", "活跃上传数已达上限")
        used = await db.scalar(select(func.sum(Attachment.size_bytes)).where(
            Attachment.user_id == uid, Attachment.upload_status == "uploaded", Attachment.deleted_at.is_(None)))
        if (reserved or 0) + (used or 0) + body.size_bytes > limits.user_bytes:
            raise UploadError(413, "SIZE_EXCEEDED", "用户存储配额不足")
        global_reserved = await db.scalar(select(func.sum(AttachmentUpload.reserved_bytes)).where(active))
        storage(settings).check_capacity(2 * body.size_bytes, 2 * (global_reserved or 0))
        attachment = Attachment(user_id=uid, filename=body.filename, size_bytes=body.size_bytes,
            sha256=body.sha256, upload_status="uploading", parse_status="pending", result_version=0,
            warnings=[], coverage={})
        db.add(attachment)
        await db.flush()
        upload = AttachmentUpload(user_id=uid, attachment_id=attachment.id,
            client_upload_id=body.client_upload_id, declared_media_type=body.declared_media_type,
            chunk_size=limits.chunk_bytes, chunk_count=(body.size_bytes-1)//limits.chunk_bytes+1,
            reserved_bytes=body.size_bytes, expires_at=now+limits.upload_ttl_seconds, state="uploading", version=1)
        db.add(upload)
        await db.flush()
        return await info(db, upload)


async def complete(uid, upload_id):
    async with transaction() as db:
        upload, attachment = await owned(db, uid, upload_id)
        check_state(upload, {"uploading", "verifying", "uploaded"})
        result = await info(db, upload)
        if upload.state != "uploading":
            return result
        missing = sorted(set(range(upload.chunk_count)).difference(result.confirmed_indices))
        if missing:
            raise UploadError(409, "STATE_CONFLICT", "仍有分片未上传", missing_indices=missing)
        upload.state = attachment.upload_status = result.state = "verifying"
        db.add(AttachmentJob(attachment_id=attachment.id, kind="finalize", generation=upload.version,
                             status="queued", attempt=0))
        return result


async def cancel(uid, upload_id):
    async with transaction() as db:
        upload, attachment = await owned(db, uid, upload_id)
        if upload.state == "uploaded":
            raise UploadError(409, "STATE_CONFLICT", "已完成的附件不能通过上传接口删除")
        if upload.state != "canceled":
            upload.version += 1
            upload.state = attachment.upload_status = "canceled"
            attachment.deleted_at = int(time.time())
            upload.reserved_bytes = 0
            await db.execute(update(AttachmentJob).where(AttachmentJob.attachment_id == attachment.id)
                             .values(status="canceled", lease_token=None))
            await db.execute(delete(AttachmentChunk).where(AttachmentChunk.upload_id == upload.id))
        return attachment.id
