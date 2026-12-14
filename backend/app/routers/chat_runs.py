"""聊天任务受理、状态查询、取消与 SSE 观察接口。"""
import hashlib
import anyio
import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import OperationalError
from app.services.sqlite_errors import is_sqlite_busy

from app.config import get_settings
from app.interview_contracts import InterviewRunFields, guard_interview_request
from app.services.interview_preparation import is_project_session, fail as interview_fail
from app.database import get_db
from app.deps import get_current_user, bearer_scheme
from app.models.chat import AgentType, ChatMessage, ChatSession, SessionStatus
from app.models.resume import Resume
from app.models.chat_run import ChatRun
from app.models.user import User
from app.schemas import AttachmentTurn
from app.services.attachments.turns import attach_turn
from app.agents import jd_extraction_messages
from app.services.attachments.context import message_cost
from langchain_core.messages import messages_to_dict

router = APIRouter(prefix="/api/chat/runs", tags=["chat runs"])
ACTIVE_RUN_STATUSES = ("queued", "running")


class ChatRunRequest(AttachmentTurn, InterviewRunFields):
    agent_type: Literal["jd", "resume", "interview"] = "jd"
    resume_id: str | None = None
    jd_context: dict[str, object] | None = None
    end_interview: bool = False
    client_request_id: str = Field(min_length=1, max_length=128)
    session_id: str | None = None
    content: str = Field(default="", max_length=50000)
    mode: Literal["new", "followup", "update"] = "new"


def serialize_run(run):
    return {key: getattr(run, key) for key in (
        "id", "session_id", "status", "phase", "cancel_requested",
        "result_text", "structured_json", "error_code", "attempt",
        "assistant_message_id",
    )}


async def get_owned_run(db, run_id, user_id):
    run = await db.get(ChatRun, run_id)
    if run is None or run.user_id != user_id:
        raise HTTPException(404, "任务不存在")
    return run


async def begin_task_write(db):
    await db.rollback()
    if db.bind.dialect.name != "sqlite":
        raise HTTPException(503, "任务接口当前仅支持 SQLite")
    await db.execute(text("BEGIN IMMEDIATE"))


@router.post("")
async def submit(request_data: ChatRunRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    guard_interview_request(request_data, get_settings())
    if not get_settings().chat_runs_enabled:
        raise HTTPException(503, "任务执行服务尚未启用")
    has_attachments = bool(request_data.attachment_ids or request_data.history_attachment_message_id)
    if not request_data.content.strip() and not has_attachments:
        raise HTTPException(422, "输入不能为空")
    if request_data.agent_type != "jd" and request_data.mode == "update":
        raise HTTPException(422, "只有 JD 支持更新模式")
    if request_data.end_interview and request_data.agent_type != "interview":
        raise HTTPException(422, "只有模拟面试支持结束面试")
    ending = request_data.agent_type == "interview" and (request_data.end_interview or
        "结束面试" in request_data.content or "面试结束" in request_data.content or request_data.content.strip() == "结束")
    if ending and has_attachments:
        raise HTTPException(422, "请先发送附件，再单独结束面试")
    user_id = user.id
    exclude = {"client_request_id"}
    # Default project fields must not change hashes of pre-existing ordinary runs.
    exclude.update(InterviewRunFields.model_fields)
    if not has_attachments:
        exclude.update(AttachmentTurn.model_fields)
    # Keep existing JD request hashes compatible across the rollout.
    if request_data.agent_type == "jd":
        exclude.add("agent_type")
    for key in ("resume_id", "jd_context", "end_interview"):
        if not getattr(request_data, key):
            exclude.add(key)
    payload = json.dumps(request_data.model_dump(exclude=exclude), sort_keys=True, ensure_ascii=False)
    request_hash = hashlib.sha256(payload.encode()).hexdigest()
    try:
        await begin_task_write(db)
        # 同一请求 ID 重试只返回原任务，避免重复调用模型。
        existing = await db.scalar(select(ChatRun).where(ChatRun.user_id == user_id, ChatRun.client_request_id == request_data.client_request_id))
        if existing:
            if existing.request_hash != request_hash:
                raise HTTPException(409, "请求 ID 已用于不同内容")
            return serialize_run(existing)
        active = select(func.count()).select_from(ChatRun).where(ChatRun.status.in_(ACTIVE_RUN_STATUSES))
        if await db.scalar(active.where(ChatRun.user_id == user_id)) >= get_settings().chat_runs_per_user:
            raise HTTPException(429, "活动任务数量已达上限")
        if await db.scalar(active) >= get_settings().chat_runs_capacity:
            raise HTTPException(429, "任务队列已满")
        if request_data.session_id:
            session = await db.get(ChatSession, request_data.session_id)
            if not session or session.user_id != user_id or session.agent_type.value != request_data.agent_type:
                raise HTTPException(404, "会话不存在")
            if await is_project_session(db, session.id):
                interview_fail(409, "INTERVIEW_MODE_CONFLICT", "资料面试不能通过普通模式继续，请返回准备页面")
            if session.status == SessionStatus.COMPLETED:
                raise HTTPException(409, "会话已结束")
            if await db.scalar(active.where(ChatRun.session_id == session.id)):
                raise HTTPException(409, "当前会话已有活动任务")
        else:
            if request_data.mode != "new":
                raise HTTPException(422, "追问或更新需要指定会话")
            session = ChatSession(user_id=user_id, agent_type=AgentType(request_data.agent_type), title=request_data.content[:40] or "附件对话")
            db.add(session)
            await db.flush()
        resume = None
        resume_id = session.resume_id if request_data.session_id else request_data.resume_id
        if request_data.session_id and request_data.resume_id and request_data.resume_id != session.resume_id:
            raise HTTPException(409, "更换简历请新建会话")
        if resume_id:
            resume = await db.get(Resume, resume_id)
            if not resume or resume.user_id != user_id:
                raise HTTPException(404, "简历不存在")
            session.resume_id = resume.id
        if request_data.agent_type != "jd" and not session.jd_content and request_data.jd_context:
            session.jd_content = json.dumps(request_data.jd_context, ensure_ascii=False)
        history = (await db.scalars(select(ChatMessage).where(ChatMessage.session_id == session.id).order_by(ChatMessage.created_at, ChatMessage.id))).all()
        previous_run = await db.scalar(select(ChatRun).where(ChatRun.session_id == session.id).order_by(ChatRun.created_at.desc(), ChatRun.id.desc()).limit(1))
        previous_context = json.loads(previous_run.input_json) if previous_run else {}
        raw_jd = request_data.content if request_data.mode == 'new' else previous_context.get('raw_jd', '')
        if request_data.mode == 'update':
            raw_jd += '\n补充或修正信息：\n' + request_data.content
        if len(raw_jd) > 50000:
            raise HTTPException(422, 'JD 累计内容超过上限，请新建分析')
        # 输入快照与消息、任务在同一事务提交，Worker 只领取已提交任务。
        context = {"request": json.loads(payload), "raw_jd": raw_jd, "jd_version": (previous_context.get('jd_version', 0) + (request_data.mode != 'followup')), "history": [{"role": m.role, "content": m.content} for m in history], "jd_context": session.jd_content}
        context.update(agent_type=request_data.agent_type, resume_context=resume.content if resume else None,
                       end_interview=ending)
        now = datetime.now(timezone.utc)
        session.updated_at = now
        user_message = ChatMessage(session_id=session.id, role="user", content=request_data.content, created_at=now)
        assistant_message = ChatMessage(session_id=session.id, role="assistant", content="", created_at=now + timedelta(microseconds=1))
        db.add_all([user_message, assistant_message])
        await db.flush()
        if has_attachments:
            plan = await attach_turn(db, user_id, request_data, user_message, request_data.agent_type, context["history"],
                                     resume=resume.content if resume else None,
                                     jd=json.loads(session.jd_content) if session.jd_content else None)
            settings = get_settings()
            context.update(attachment_messages=messages_to_dict(plan.messages), attachment_usage=plan.usage,
                           verified_model=settings.openai_model, verified_endpoint=settings.openai_base_url)
            if request_data.agent_type == "jd" and request_data.mode != "followup":
                # prepare places source-data messages immediately before the final user question.
                for message in plan.messages[-1-len(plan.usage["sources"]):-1]:
                    context["raw_jd"] += "\n" + message.content
                if len(context["raw_jd"]) > 50000:
                    raise HTTPException(422, "JD 附件全文超过结构化提取上限，请缩小内容")
        if request_data.mode == "update" and previous_context.get("attachment_extraction"):
            context["attachment_extraction"] = previous_context["attachment_extraction"]
        if request_data.agent_type == "jd" and has_attachments and request_data.mode != "followup":
            context["attachment_extraction"] = {"model": settings.openai_model, "endpoint": settings.openai_base_url}
        if request_data.mode == "followup" and previous_context.get("attachment_extraction"):
            context["attachment_extraction"] = previous_context["attachment_extraction"]
        if request_data.mode != "followup" and context.get("attachment_extraction"):
            settings = get_settings()
            profile = context["attachment_extraction"]
            if (not settings.chat_attachments_enabled or profile["model"] != settings.attachment_verified_model
                    or profile["model"] != settings.openai_model or profile["endpoint"] != settings.openai_base_url
                    or profile["endpoint"].rstrip("/") != settings.attachment_verified_base_url.rstrip("/")):
                raise HTTPException(503, "附件提取模型配置已改变")
            cost = sum(message_cost(m) for m in jd_extraction_messages(context["raw_jd"])) + 16
            if cost + settings.attachment_output_tokens > settings.attachment_context_tokens:
                raise HTTPException(422, {"code":"CONTEXT_BUDGET_EXCEEDED", "message":"JD 结构化提取超出上下文预算"})
            profile.update(input_tokens=cost, output_tokens=settings.attachment_output_tokens)
        run = ChatRun(user_id=user_id, session_id=session.id, client_request_id=request_data.client_request_id,
                      request_hash=request_hash, input_json=json.dumps(context, ensure_ascii=False),
                      created_at=now,
                      user_message_id=user_message.id, assistant_message_id=assistant_message.id)
        db.add(run)
        await db.flush()
        result = serialize_run(run)
        await db.commit()
        return result
    except OperationalError as exc:
        if is_sqlite_busy(exc):
            raise HTTPException(503, '任务数据库忙，请稍后重试',
                                headers={'Retry-After': '1'}) from exc
        raise
    finally:
        await db.rollback()


@router.get("/{run_id}")
async def get_run(run_id: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return serialize_run(await get_owned_run(db, run_id, user.id))


@router.post("/{run_id}/cancel")
async def cancel(run_id: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user_id = user.id
    try:
        await begin_task_write(db)
        run = await get_owned_run(db, run_id, user_id)
        if run.status in ACTIVE_RUN_STATUSES:
            run.cancel_requested = True
            if run.status == "queued":
                run.status = "cancelled"
        result = serialize_run(run)
        await db.commit()
        return result
    except OperationalError as exc:
        if is_sqlite_busy(exc):
            raise HTTPException(503, '任务数据库忙，请稍后重试',
                                headers={'Retry-After': '1'}) from exc
        raise
    finally:
        await db.rollback()


@router.get('/{run_id}/events')
async def run_events(run_id: str, after: str = '0-0',
                     user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db),
                     credentials=Depends(bearer_scheme)):
    import re
    from sse_starlette.sse import EventSourceResponse
    from app.database import async_session_factory
    from app.services.run_events import RunEvents
    if not re.fullmatch(r'\d{1,20}-\d{1,20}', after):
        raise HTTPException(422, '无效事件游标')
    user_id = user.id
    await get_owned_run(db, run_id, user_id)
    await db.rollback()

    async def generate():
        events = None
        cursor = after
        try:
            events = RunEvents()
            # Snapshot and cursor are obtained from one atomic Redis hash read.
            initial = True
            while True:
                # SSE disconnect uses AnyIO level cancellation. Shield this short
                # DB unit, including acquire/rollback/close, so pool bookkeeping
                # cannot be interrupted. Never shield Redis waits or yields.
                auth_expired = False
                with anyio.CancelScope(shield=True):
                    async with async_session_factory() as check:
                        try:
                            await get_current_user(credentials, check)
                        except HTTPException:
                            auth_expired = True
                        if not auth_expired:
                            run = await get_owned_run(check, run_id, user_id)
                            persisted_snapshot = serialize_run(run)
                if auth_expired:
                    yield {'event': 'auth_expired', 'data': '{}'}
                    return
                if initial:
                    usage = json.loads(run.input_json).get("attachment_usage")
                    if usage:
                        yield {"event":"attachment_context", "data":json.dumps(usage, ensure_ascii=False)}
                if run.status not in ACTIVE_RUN_STATUSES:
                    yield {'event': 'snapshot', 'data': json.dumps(persisted_snapshot, ensure_ascii=False)}
                    yield {'event': 'completed' if run.status == 'succeeded' else run.status, 'data': json.dumps(persisted_snapshot, ensure_ascii=False)}
                    return
                snapshot = await events.snapshot(run_id)
                # Always replace on connection, also heals trimmed or lost streams.
                if snapshot:
                    value, cursor = snapshot
                    yield {'id': cursor, 'event': 'snapshot', 'data': json.dumps(value, ensure_ascii=False)}
                elif initial:
                    yield {'event': 'snapshot', 'data': json.dumps(persisted_snapshot, ensure_ascii=False)}
                initial = False
                batches = await events.read(run_id, cursor)
                for _, entries in batches:
                    for event_id, fields in entries:
                        cursor = event_id
                        yield {'id': event_id, 'event': fields['event'], 'data': fields['data']}
        except Exception:
            yield {'event': 'unavailable', 'data': '{}'}
        finally:
            if events:
                await events.close()

    return EventSourceResponse(generate(), headers={'Cache-Control': 'no-store'})


@router.get('')
async def session_runs(session_id: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    runs = await db.scalars(select(ChatRun).where(ChatRun.session_id == session_id, ChatRun.user_id == user.id)
                           .order_by(ChatRun.created_at.desc(), ChatRun.id.desc()).limit(1))
    return [serialize_run(run) for run in runs]
