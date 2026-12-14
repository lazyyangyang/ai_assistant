"""Bind one user turn and its verified source snapshots inside the caller's transaction."""
from fastapi import HTTPException
from sqlalchemy import select

from app.agents import build_agent_messages
from app.config import get_settings
from app.models.attachment import ChatMessageAttachment
from app.models.chat import ChatMessage, ChatSession
from app.services.attachments.context import Selection, prepare
from app.services.attachments.uploads import UploadError


async def attach_turn(db, uid, req, msg, agent_type, history, resume=None, jd=None):
    if set(req.attachment_versions) != set(req.attachment_ids) or not set(req.accepted_partial_versions) <= set(req.attachment_ids):
        raise HTTPException(422, "附件与版本清单不一致")
    selections = [Selection(key, req.attachment_versions[key],
                            req.accepted_partial_versions.get(key) == req.attachment_versions[key])
                  for key in req.attachment_ids]
    if req.history_attachment_message_id:
        if selections or not req.session_id:
            raise HTTPException(422, "引用历史附件需要当前会话和独立的历史消息编号")
        links = (await db.scalars(select(ChatMessageAttachment).join(ChatMessage,
            ChatMessage.id == ChatMessageAttachment.message_id).join(ChatSession,
            ChatSession.id == ChatMessage.session_id).where(ChatSession.id == req.session_id,
            ChatSession.user_id == uid, ChatMessage.id == req.history_attachment_message_id)
            .order_by(ChatMessageAttachment.ordinal))).all()
        if not links:
            raise HTTPException(404, "历史附件消息不存在")
        selections = [Selection(link.attachment_id, link.result_version,
                                link.snapshot.get("parse_status") == "partial") for link in links]
    messages = build_agent_messages(agent_type, history + [{"role": "user", "content": msg.content}], resume, jd)
    try:
        plan = await prepare(db, uid, selections, messages, get_settings())
    except UploadError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc
    for ordinal, source in enumerate(plan.usage["sources"]):
        db.add(ChatMessageAttachment(message_id=msg.id, attachment_id=source["attachment_id"],
            result_version=source["result_version"], ordinal=ordinal, snapshot=source))
    return plan
