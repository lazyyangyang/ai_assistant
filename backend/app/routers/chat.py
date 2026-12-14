"""SSE streaming chat endpoint."""

import json
import hashlib
import anyio
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.agents import extract_interview_feedback, stream_agent_response, stream_attachment_response
from app.config import get_settings
from app.interview_contracts import InterviewRunFields, guard_interview_request
from app.services.interview_preparation import is_project_session, installed, fail as interview_fail
from app.models.interview import InterviewSnapshot, InterviewMaterial, InterviewTurn, InterviewReport
from app.models.attachment import Attachment, AttachmentChatRequest, ChatMessageAttachment
from app.services.attachments.turns import attach_turn
from app.services.attachments.uploads import UploadError
from app.routers.chat_runs import begin_task_write
from app.services.sqlite_errors import is_sqlite_busy
from app.database import get_db
from app.deps import get_current_user
from app.models.chat import AgentType, ChatMessage, ChatSession, SessionStatus
from app.models.chat_run import ChatRun
from app.models.resume import Resume
from app.models.user import User
from app.schemas import ChatMessageOut, ChatRequest, ChatSessionOut

router = APIRouter(prefix="/api/chat", tags=["chat"])


def _format_interview_feedback_summary(feedback: dict[str, object]) -> str:
    overall_score = feedback.get("overallScore")
    overall_summary = feedback.get("overallSummary")
    aspects = feedback.get("aspects")
    improvements = feedback.get("improvements")

    lines: list[str] = []
    if isinstance(overall_score, (int, float)):
        lines.append(f"面试结束。总体评分：{int(overall_score)}/10")
    else:
        lines.append("面试结束。")

    if isinstance(overall_summary, str) and overall_summary.strip():
        lines.append(overall_summary.strip())

    # Keep assistant message concise; detailed visualization is on the end page.
    if isinstance(improvements, list) and improvements:
        lines.append("改进建议（优先级）：")
        for item in improvements[:6]:
            if isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                detail = str(item.get("detail") or "").strip()
                priority = str(item.get("priority") or "").strip()
                prefix = f"[{priority}] " if priority else ""
                if title or detail:
                    lines.append(f"- {prefix}{title or detail}{f'：{detail}' if title and detail else ''}")
            elif isinstance(item, str):
                lines.append(f"- {item}")

    # Optionally include one-line aspect hints.
    if isinstance(aspects, list) and aspects:
        lines.append("分项评分概览：")
        for item in aspects[:5]:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                score = item.get("score")
                if name and isinstance(score, (int, float)):
                    lines.append(f"- {name}：{int(score)}/10")

    return "\n".join(lines).strip()


def _pick_round_user_message(req: ChatRequest) -> str:
    for msg in reversed(req.messages):
        if msg.role == "user" and msg.content.strip():
            return msg.content.strip()
    return ""


async def _get_or_create_session(
    req: ChatRequest,
    user: User,
    db: AsyncSession,
) -> ChatSession:
    if req.session_id:
        result = await db.execute(
            select(ChatSession).where(
                ChatSession.id == req.session_id,
                ChatSession.user_id == user.id,
            )
        )
        session = result.scalar_one_or_none()
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="会话不存在",
            )
        if req.resume_id:
            session.resume_id = req.resume_id
            session.updated_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(session)
        return session

    title_seed = _pick_round_user_message(req)
    title = title_seed[:40] if title_seed else "新对话"
    session = ChatSession(
        user_id=user.id,
        agent_type=AgentType(req.agent_type),
        title=title,
        resume_id=req.resume_id,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


async def _event_generator(
    req: ChatRequest,
    db: AsyncSession,
    session: ChatSession,
    resume_context: str | None,
    jd_context: dict[str, object] | None,
) -> AsyncGenerator[dict, None]:
    """Yield SSE events: token chunks then a [DONE] sentinel."""
    user_content = _pick_round_user_message(req)
    if user_content:
        db.add(
            ChatMessage(
                session_id=session.id,
                role="user",
                content=user_content,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.updated_at = datetime.now(timezone.utc)
        await db.commit()

    # Build LLM history strictly from persisted DB messages, so interview memory
    # survives refresh and does not rely on the frontend sending full `messages[]`.
    history_result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.created_at.asc())
    )
    history_messages = list(history_result.scalars().all())
    history = [{"role": m.role, "content": m.content} for m in history_messages]

    assistant_msg = ChatMessage(session_id=session.id, role="assistant", content="", created_at=datetime.now(timezone.utc))
    db.add(assistant_msg)
    session.updated_at = datetime.now(timezone.utc)
    await db.commit()

    should_end_interview = bool(
        req.agent_type == "interview"
        and user_content
        and (
            "结束面试" in user_content
            or "面试结束" in user_content
            or user_content.strip() == "结束"
        )
    )

    if should_end_interview:
        feedback = await extract_interview_feedback(
            history=history,
            resume_context=resume_context,
            jd_context=jd_context,
        )
        session.feedback = json.dumps(feedback, ensure_ascii=False)
        session.status = SessionStatus.COMPLETED

        assistant_text = _format_interview_feedback_summary(feedback)
        assistant_msg.content = assistant_text
        session.updated_at = datetime.now(timezone.utc)
        await db.commit()

        yield {
            "event": "token",
            "data": json.dumps({"content": assistant_text}, ensure_ascii=False),
        }
        yield {"event": "done", "data": "[DONE]"}
        return

    partial = ""
    try:
        async for token in stream_agent_response(
            req.agent_type,
            history,
            resume_context=resume_context,
            jd_context=jd_context,
        ):
            partial += token
            assistant_msg.content = partial
            session.updated_at = datetime.now(timezone.utc)
            await db.commit()
            yield {
                "event": "token",
                "data": json.dumps({"content": token}, ensure_ascii=False),
            }
    except Exception:
        await db.rollback()
        raise

    yield {"event": "done", "data": "[DONE]"}


@router.post("/stream")
async def chat_stream(
    req: ChatRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    guard_interview_request(req, get_settings())
    if req.session_id:
        owned_session = await db.scalar(select(ChatSession).where(ChatSession.id == req.session_id, ChatSession.user_id == user.id))
        if owned_session and await is_project_session(db, req.session_id):
            interview_fail(409, "INTERVIEW_MODE_CONFLICT", "资料面试不能通过普通模式继续，请返回准备页面")
    if req.agent_type == 'jd':
        raise HTTPException(410, 'JD 已启用异步任务，请升级客户端并使用 /api/chat/runs')
    if req.session_id and await db.scalar(select(ChatRun.id).where(ChatRun.session_id == req.session_id).limit(1)):
        raise HTTPException(410, '此会话已使用异步任务，请使用 /api/chat/runs')
    if req.attachment_ids or req.history_attachment_message_id:
        return await attachment_stream(req, user.id, db)
    resume_context: str | None = None
    if req.resume_id:
        resume_result = await db.execute(
            select(Resume).where(
                Resume.id == req.resume_id,
                Resume.user_id == user.id,
            )
        )
        resume = resume_result.scalar_one_or_none()
        if resume is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="简历不存在",
            )
        resume_context = resume.content

    session = await _get_or_create_session(req, user, db)
    if resume_context is None and session.resume_id:
        resume_result = await db.execute(
            select(Resume).where(
                Resume.id == session.resume_id,
                Resume.user_id == user.id,
            )
        )
        resume = resume_result.scalar_one_or_none()
        if resume is not None:
            resume_context = resume.content

    return EventSourceResponse(
        _event_generator(
            req,
            db,
            session,
            resume_context,
            req.jd_context,
        ),
        media_type="text/event-stream",
        headers={"X-Session-Id": session.id},
    )


async def attachment_stream(req, uid, db):
    if not get_settings().chat_attachments_enabled:
        raise HTTPException(503, "聊天附件功能已关闭")
    if not req.client_request_id:
        raise HTTPException(422, "附件消息需要 client_request_id")
    if req.messages and req.messages[-1].role != "user":
        raise HTTPException(422, "附件只能关联本轮用户消息")
    content = req.messages[-1].content.strip() if req.messages else ""
    if req.agent_type == "interview" and ("结束面试" in content or "面试结束" in content or content == "结束"):
        raise HTTPException(422, "请先发送附件，再单独结束面试")
    digest = hashlib.sha256(json.dumps(req.model_dump(exclude=set(InterviewRunFields.model_fields)), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    try:
        await begin_task_write(db)
        prior = await db.scalar(select(AttachmentChatRequest).where(
            AttachmentChatRequest.user_id == uid, AttachmentChatRequest.client_request_id == req.client_request_id))
        if prior:
            if prior.request_hash != digest:
                raise HTTPException(409, "请求编号已用于不同内容")
            msg = await db.get(ChatMessage, prior.message_id)
            raise HTTPException(409, dict(session_id=msg.session_id, message_id=msg.id,
                                          generation_status=prior.generation_status))
        if req.session_id:
            session = await db.get(ChatSession, req.session_id)
            if not session or session.user_id != uid or session.agent_type.value != req.agent_type:
                raise HTTPException(404, "会话不存在")
            if session.status == SessionStatus.COMPLETED:
                raise HTTPException(409, "会话已结束")
        else:
            session = ChatSession(user_id=uid, agent_type=AgentType(req.agent_type), title=content[:40] or "附件对话")
            db.add(session)
            await db.flush()
        resume = None
        if req.resume_id or session.resume_id:
            resume = await db.get(Resume, req.resume_id or session.resume_id)
            if not resume or resume.user_id != uid:
                raise HTTPException(404, "简历不存在")
            session.resume_id = resume.id
        history = (await db.scalars(select(ChatMessage).where(ChatMessage.session_id == session.id)
                                   .order_by(ChatMessage.created_at, ChatMessage.id))).all()
        now = datetime.now(timezone.utc)
        session.updated_at = now
        msg = ChatMessage(session_id=session.id, role="user", content=content, created_at=now)
        answer = ChatMessage(session_id=session.id, role="assistant", content="", created_at=now+timedelta(microseconds=1))
        db.add_all([msg, answer])
        await db.flush()
        plan = await attach_turn(db, uid, req, msg, req.agent_type,
            [{"role": m.role, "content": m.content} for m in history], resume.content if resume else None, req.jd_context)
        record = AttachmentChatRequest(user_id=uid, client_request_id=req.client_request_id,
            request_hash=digest, message_id=msg.id, generation_status="running", context_usage=plan.usage)
        db.add(record)
        await db.commit()
    except OperationalError as exc:
        await db.rollback()
        if is_sqlite_busy(exc):
            raise HTTPException(503, "聊天数据库忙，请重试") from exc
        raise
    except Exception:
        await db.rollback()
        raise

    async def generate():
        try:
            yield {"event": "attachment_context", "data": json.dumps(plan.usage, ensure_ascii=False)}
            async for token in stream_attachment_response(plan):
                answer.content += token
                await db.commit()
                yield {"event": "token", "data": json.dumps({"content": token}, ensure_ascii=False)}
            record.generation_status = "succeeded"
            await db.commit()
            yield {"event": "done", "data": "[DONE]"}
        except Exception as exc:
            yield {"event": "error", "data": json.dumps({"code": exc.code if isinstance(exc, UploadError)
                else "GENERATION_FAILED", "message": "附件上下文已准备，回答生成失败"}, ensure_ascii=False)}
        finally:
            with anyio.CancelScope(shield=True):
                if record.generation_status == "running":
                    record.generation_status = "failed"
                    await db.commit()
    return EventSourceResponse(generate(), headers={"X-Session-Id": session.id})


@router.get("/sessions", response_model=list[ChatSessionOut])
async def list_sessions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc())
    )
    return list(result.scalars().all())


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessageOut])
async def list_session_messages(
    session_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    session_result = await db.execute(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.user_id == user.id,
        )
    )
    if session_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在",
        )

    message_result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.asc())
    )
    messages = list(message_result.scalars().all())
    result = [{key: getattr(m, key) for key in ("id","session_id","role","content","created_at","updated_at")}
              | {"attachments": []} for m in messages]
    conn = await db.connection()
    if messages and await conn.run_sync(lambda c: inspect(c).has_table("chat_message_attachments")):
        by_id = {m["id"]: m for m in result}
        for link in await db.scalars(select(ChatMessageAttachment).join(ChatMessage,
                ChatMessage.id == ChatMessageAttachment.message_id).where(ChatMessage.session_id == session_id)
                .order_by(ChatMessageAttachment.ordinal)):
            by_id[link.message_id]["attachments"].append(link.snapshot)
        for request in await db.scalars(select(AttachmentChatRequest).join(ChatMessage,
                ChatMessage.id == AttachmentChatRequest.message_id).where(ChatMessage.session_id == session_id)):
            by_id[request.message_id].update(context_usage=request.context_usage, generation_status=request.generation_status)
        linked_ids = [m["id"] for m in result if m["attachments"] and "context_usage" not in m]
        if linked_ids:
            for run in await db.scalars(select(ChatRun).where(ChatRun.session_id == session_id,
                    ChatRun.user_message_id.in_(linked_ids))):
                by_id[run.user_message_id].update(context_usage=json.loads(run.input_json).get("attachment_usage"),
                                                  generation_status=run.status)
    return result

@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    uid = user.id
    try:
        await begin_task_write(db)
        session = await db.scalar(select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == uid))
        if session is None:
            raise HTTPException(404, "会话不存在")
        messages = select(ChatMessage.id).where(ChatMessage.session_id == session_id)
        active_run = await db.scalar(select(ChatRun.id).where(ChatRun.session_id == session_id,
            ChatRun.status.in_(("queued", "running"))).limit(1))
        conn = await db.connection()
        has_attachments = await conn.run_sync(lambda c: inspect(c).has_table("chat_message_attachments"))
        if active_run or (has_attachments and await db.scalar(select(AttachmentChatRequest.id).where(
                AttachmentChatRequest.message_id.in_(messages), AttachmentChatRequest.generation_status == "running").limit(1))):
            raise HTTPException(409, "会话正在生成，请稍后删除")
        if has_attachments:
            affected = select(ChatMessageAttachment.attachment_id).where(ChatMessageAttachment.message_id.in_(messages))
            affected_ids = set(await db.scalars(affected))
            await db.execute(delete(AttachmentChatRequest).where(AttachmentChatRequest.message_id.in_(messages)))
            await db.execute(delete(ChatMessageAttachment).where(ChatMessageAttachment.message_id.in_(messages)))
            has_snapshots = await installed(db)
            if has_snapshots:
                snapshots = select(InterviewSnapshot.id).where(InterviewSnapshot.session_id == session_id)
                if await conn.run_sync(lambda c: inspect(c).has_table('interview_reports')):
                    await db.execute(delete(InterviewReport).where(InterviewReport.snapshot_id.in_(snapshots)))
                if await conn.run_sync(lambda c: inspect(c).has_table('interview_turns')):
                    await db.execute(delete(InterviewTurn).where(InterviewTurn.snapshot_id.in_(snapshots)))
                affected_ids.update(await db.scalars(select(InterviewMaterial.attachment_id).where(InterviewMaterial.snapshot_id.in_(snapshots))))
                await db.execute(delete(InterviewMaterial).where(InterviewMaterial.snapshot_id.in_(snapshots)))
                await db.execute(delete(InterviewSnapshot).where(InterviewSnapshot.session_id == session_id))
            # Only the final reference starts a fresh retention window.
            for aid in affected_ids:
                still_linked = await db.scalar(select(ChatMessageAttachment.id).where(ChatMessageAttachment.attachment_id == aid).limit(1))
                if has_snapshots:
                    still_linked = still_linked or await db.scalar(select(InterviewMaterial.id).where(InterviewMaterial.attachment_id == aid).limit(1))
                if not still_linked:
                    await db.execute(update(Attachment).where(Attachment.id == aid).values(updated_at=datetime.now(timezone.utc)))
        await db.execute(delete(ChatRun).where(ChatRun.session_id == session_id))
        await db.execute(delete(ChatMessage).where(ChatMessage.session_id == session_id))
        await db.execute(delete(ChatSession).where(ChatSession.id == session_id))
        await db.commit()
    except OperationalError as exc:
        await db.rollback()
        if is_sqlite_busy(exc):
            raise HTTPException(503, "聊天数据库忙，请重试") from exc
        raise
    return Response(status_code=204)
