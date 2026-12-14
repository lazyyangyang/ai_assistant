import hashlib
import json
from datetime import datetime, timezone
from pathlib import PurePosixPath

from fastapi import HTTPException
from sqlalchemy import inspect, select

from app.models.attachment import Attachment
from app.models.chat import AgentType, ChatSession
from app.models.interview import InterviewMaterial, InterviewSnapshot
from app.models.resume import Resume


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def installed(db):
    conn = await db.connection()
    return await conn.run_sync(lambda c: all(inspect(c).has_table(name)
        for name in ("interview_snapshots", "interview_materials")))


async def is_project_session(db, session_id):
    return bool(await db.scalar(select(InterviewSnapshot.id).where(InterviewSnapshot.session_id == session_id))) if await installed(db) else False


async def material_linked(db, attachment_id):
    return await db.scalar(select(InterviewMaterial.id).where(InterviewMaterial.attachment_id == attachment_id).limit(1)) if await installed(db) else None


def material_info(a):
    supported = PurePosixPath(a.filename.replace("\\", "/")).suffix.lower() in (".txt", ".md", ".pdf", ".docx")
    can_prepare = supported and a.upload_status == "uploaded" and a.parse_status in ("ready", "partial")
    return dict(id=a.id, filename=a.filename, result_version=a.result_version,
                parse_status=a.parse_status, warnings=a.warnings, coverage=a.coverage,
                can_prepare=can_prepare, index_status="not_built", can_start=False)


async def snapshot_response(db, snapshot):
    invalid = []
    for item in snapshot.payload["materials"]:
        a = await db.get(Attachment, item["attachment_id"])
        if (not a or a.user_id != snapshot.user_id or a.deleted_at is not None
                or a.result_version != item["result_version"] or not material_info(a)["can_prepare"]):
            invalid.append(item["attachment_id"])
    return dict(id=snapshot.id, session_id=snapshot.session_id, payload=snapshot.payload,
                invalid_material_ids=invalid, can_start=False,
                state="invalidated" if invalid else "awaiting_index")


async def create_snapshot(db, uid, request, settings):
    """Caller holds a short write transaction. No filesystem or provider calls."""
    request_hash = digest(canonical(request.model_dump(exclude={"client_request_id"})))
    previous = await db.scalar(select(InterviewSnapshot).where(
        InterviewSnapshot.user_id == uid, InterviewSnapshot.client_request_id == request.client_request_id))
    if previous:
        if previous.request_hash != request_hash:
            fail(409, "INTERVIEW_REQUEST_CONFLICT", "请求 ID 已用于另一份确认清单")
        return await snapshot_response(db, previous)
    resume = await db.get(Resume, request.resume_id)
    if not resume or resume.user_id != uid:
        fail(404, "INTERVIEW_RESOURCE_UNAVAILABLE", "资料不存在")
    if resume.version != request.resume_version:
        fail(409, "INTERVIEW_VERSION_CONFLICT", "简历版本已改变，请重新确认")
    if not resume.content.strip():
        fail(409, "INTERVIEW_NOT_READY", "简历正文为空")
    now = datetime.now(timezone.utc).isoformat()
    materials = []
    for selected in request.materials:
        a = await db.get(Attachment, selected.attachment_id)
        if not a or a.user_id != uid or a.deleted_at is not None:
            fail(404, "INTERVIEW_RESOURCE_UNAVAILABLE", "资料不存在")
        if a.result_version != selected.result_version:
            fail(409, "INTERVIEW_VERSION_CONFLICT", "资料解析版本已改变，请重新预览")
        if not material_info(a)["can_prepare"]:
            fail(409, "INTERVIEW_NOT_READY", "仅支持已解析的 TXT、MD、文字 PDF 和 DOCX")
        if a.parse_status == "partial" and selected.accepted_partial_version != a.result_version:
            fail(409, "INTERVIEW_PARTIAL_NOT_ACCEPTED", "请预览并确认当前版本的部分解析结果")
        materials.append(dict(attachment_id=a.id, filename=a.filename, result_version=a.result_version,
            sha256=a.sha256, warnings=a.warnings, coverage=a.coverage,
            accepted_partial_version=selected.accepted_partial_version,
            accepted_partial_at=now if selected.accepted_partial_version else None))
    session = ChatSession(user_id=uid, agent_type=AgentType.INTERVIEW, title="项目资料面试准备",
                          resume_id=resume.id, jd_content=canonical(request.jd_context) if request.jd_context is not None else None)
    db.add(session)
    await db.flush()
    config = settings.interview_retrieval.model_dump()
    payload = dict(schema_version="interview-v1", mode="project", user_id=uid, session_id=session.id,
        provider_endpoint=settings.openai_base_url.rstrip('/'),
        embedding_provider_endpoint=settings.embedding_endpoint,
        resume=dict(id=resume.id, version=resume.version, title=resume.title, content=resume.content, sha256=digest(resume.content)),
        jd_context=request.jd_context, jd_sha256=digest(canonical(request.jd_context)) if request.jd_context is not None else None,
        materials=materials, config=config, config_sha256=digest(canonical(config)), created_at=now)
    snapshot = InterviewSnapshot(user_id=uid, session_id=session.id, client_request_id=request.client_request_id,
                                 request_hash=request_hash, payload=payload)
    db.add(snapshot)
    await db.flush()
    db.add_all([InterviewMaterial(snapshot_id=snapshot.id, attachment_id=m["attachment_id"],
                                 result_version=m["result_version"]) for m in materials])
    await db.flush()
    return await snapshot_response(db, snapshot)
