"""Short-transaction project admission, explicit retries and read-only recovery."""
import copy
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, inspect, select

from app.interview_contracts import project_capabilities
from app.models.chat import ChatMessage, ChatSession, SessionStatus
from app.models.chat_run import ChatRun
from app.models.interview import InterviewSnapshot, InterviewTurn
from app.services import interview_index as indexes, interview_retrieval as retrieval
from app.services.interview_preparation import canonical, digest, fail
from app.services import interview_reports as reports

ACTIVE = ('queued', 'running')
RETRYABLE = ('failed', 'cancelled', 'interrupted')
FOCI = ('个人职责与贡献', '架构与技术选择', '异常处理与可靠性', '方案权衡与改进', '验证与效果')


class ProjectRunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_request_id: str = Field(min_length=1, max_length=128)
    snapshot_id: str = Field(min_length=1, max_length=128)
    action: Literal['question', 'report'] = 'question'
    previous_question_id: str | None = Field(default=None, min_length=1, max_length=128)
    content: str = Field(default='', max_length=50000)
    project: str | None = Field(default=None, max_length=200)
    project_attachment_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=5)
    retry_of_run_id: str | None = Field(default=None, min_length=1, max_length=128)
    retrieval_fallback: Literal['none', 'ordinary_once'] = 'none'

    @model_validator(mode='after')
    def retry_input(self):
        if self.action == 'report' and (self.project or self.project_attachment_ids or self.retrieval_fallback != 'none'):
            raise ValueError('报告不能更换项目范围或普通降级')
        if len(set(self.project_attachment_ids)) != len(self.project_attachment_ids):
            raise ValueError('项目资料不可重复')
        if self.retry_of_run_id:
            if self.previous_question_id or self.content or self.project or self.project_attachment_ids:
                raise ValueError('重试必须复用原回答和项目范围')
        elif self.retrieval_fallback != 'none':
            raise ValueError('单轮降级必须关联失败任务')
        return self


async def installed(db):
    conn = await db.connection()
    return await conn.run_sync(lambda c: all(inspect(c).has_table(name) for name in (
        'interview_snapshots', 'interview_materials', 'interview_indexes', 'interview_index_chunks', 'interview_turns', 'chat_runs')))


async def owned_snapshot(db, uid, sid):
    conn = await db.connection()
    if not await conn.run_sync(lambda c: inspect(c).has_table('interview_snapshots')):
        fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '会话不存在')
    snapshot = await db.scalar(select(InterviewSnapshot).where(InterviewSnapshot.user_id == uid, InterviewSnapshot.session_id == sid))
    if not snapshot:
        fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '会话不存在')
    return snapshot


async def latest(db, uid, sid):
    # Logical order must survive equal timestamps or a wall-clock correction.
    return await db.scalar(select(ChatRun).where(ChatRun.user_id == uid, ChatRun.session_id == sid)
        .order_by((func.coalesce(func.json_extract(ChatRun.input_json, '$.action'), 'question') == 'report').desc(),
                  func.json_extract(ChatRun.input_json, '$.turn_number').desc(),
                  func.json_extract(ChatRun.input_json, '$.retry_sequence').desc(),
                  ChatRun.created_at.desc(), ChatRun.id.desc()).limit(1))


def fallback_allowed(run):
    return bool(run and run.status == 'failed' and run.phase == 'retrieving'
        and run.error_code in ('INTERVIEW_RETRIEVAL_FAILED', 'INTERVIEW_TIMEOUT'))


async def admit(db, uid, sid, request, settings):
    """Caller holds BEGIN IMMEDIATE, commits run+messages together. No network calls."""
    snapshot = await owned_snapshot(db, uid, sid)
    if snapshot.id != request.snapshot_id:
        fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '资料快照不存在')
    caps = project_capabilities(settings)
    if not caps.enabled or not await installed(db):
        fail(503, 'INTERVIEW_DEPENDENCY_UNAVAILABLE', '资料面试任务尚未开放或数据库未准备')
    excluded = {'client_request_id'} | ({'action'} if request.action == 'question' else set())
    key = digest(canonical({'session_id': sid, 'snapshot_hash': digest(canonical(snapshot.payload)),
                            'request': request.model_dump(exclude=excluded)}))
    existing = await db.scalar(select(ChatRun).where(ChatRun.user_id == uid, ChatRun.client_request_id == request.client_request_id))
    if existing:
        if existing.request_hash != key:
            fail(409, 'INTERVIEW_REQUEST_CONFLICT', '请求 ID 已用于其他内容')
        return existing
    if request.action == 'report':
        if not settings.interview_reports_enabled or not await reports.installed(db):
            fail(503, 'INTERVIEW_REPORT_UNAVAILABLE', '资料报告尚未开放或报告表未安装')
        if (await db.get(ChatSession, sid)).status != SessionStatus.ACTIVE:
            fail(409, 'INTERVIEW_REPORT_CONFLICT', '面试已完成')
    else:
        await retrieval.validate_snapshot(db, SimpleNamespace(session_id=sid, user_id=uid), settings)
    # All confirmed files must be ready at admission, even if this turn is an introduction.
    for source in snapshot.payload['materials'] if request.action == 'question' else []:
        await indexes.read_ready(db, uid, source['attachment_id'], source['result_version'], settings)
    active = select(func.count()).select_from(ChatRun).where(ChatRun.status.in_(ACTIVE))
    if await db.scalar(active.where(ChatRun.session_id == sid)):
        fail(409, 'INTERVIEW_RUN_ACTIVE', '当前会话已有活动任务，请恢复观察')
    if (await db.scalar(active.where(ChatRun.user_id == uid)) >= settings.chat_runs_per_user
            or await db.scalar(active) >= settings.chat_runs_capacity):
        fail(429, 'INTERVIEW_QUEUE_FULL', '任务数量已达上限，请稍后重试')
    previous = await latest(db, uid, sid)
    previous_context = json.loads(previous.input_json) if previous else {}
    if previous_context.get('action') == 'report' and (request.action != 'report' or not request.retry_of_run_id):
        fail(409, 'INTERVIEW_REPORT_PENDING', '问答已冻结，请恢复或显式重试报告')
    completed = list(await db.scalars(select(InterviewTurn).where(InterviewTurn.snapshot_id == snapshot.id,
                                                                InterviewTurn.status == 'completed')))
    completed.sort(key=lambda row: row.payload['turn_number'])
    now = datetime.now(timezone.utc)
    run_id = uuid.uuid4().hex
    if request.retry_of_run_id:
        if not previous or previous.id != request.retry_of_run_id or previous.status not in RETRYABLE:
            fail(409, 'INTERVIEW_RETRY_CONFLICT', '只能重试本会话最近的未完成任务')
        context = copy.deepcopy(json.loads(previous.input_json))
        if context.get('action', 'question') != request.action:
            fail(409, 'INTERVIEW_RETRY_CONFLICT', '重试类型与原任务不一致')
        sequence = context.get('retry_sequence', 1) + 1
        if sequence > settings.interview_retrieval.max_attempts:
            fail(409, 'INTERVIEW_RETRY_LIMIT', '本逻辑题已达到尝试上限，请新建面试')
        if request.retrieval_fallback == 'ordinary_once' and not fallback_allowed(previous):
            fail(409, 'INTERVIEW_FALLBACK_NOT_ALLOWED', '仅检索服务失败后可主动选择本轮普通提问')
        if context.get('turn_number') != len(completed)+1 or context.get('interview_snapshot_id') != snapshot.id:
            fail(409, 'INTERVIEW_RETRY_CONFLICT', '原任务已失效或本题已有有效结果')
        user_message_id = previous.user_message_id
        context.update(retry_sequence=sequence, retry_of_run_id=previous.id,
                       retrieval_fallback=request.retrieval_fallback)
        if request.action == 'report' and context['report_profile'] != reports.profile(settings):
            fail(409, 'INTERVIEW_INPUT_MISMATCH', '报告模型配置已变化，请恢复原配置后重试')
    elif request.action == 'report':
        expected = completed[-1].payload['question_id'] if completed else None
        if request.previous_question_id != expected:
            fail(409, 'INTERVIEW_PAIRING_INVALID', '请核对最近有效问题后结束面试')
        if request.content.strip() in ('结束', '结束面试', '面试结束'):
            fail(422, 'INTERVIEW_PAIRING_INVALID', '结束指令不能作为回答')
        if request.content and not expected:
            fail(422, 'INTERVIEW_PAIRING_INVALID', '尚无有效问题，不能提交回答')
        message = ChatMessage(session_id=sid, role='user', content=request.content if request.content.strip() else '结束资料面试', created_at=now)
        db.add(message); await db.flush()
        user_message_id = message.id
        frozen = await reports.collect(db, snapshot, (expected, message.id) if request.content.strip() else None)
        context = dict(admission_version='project-run-v1', action='report', interview_mode='project', agent_type='interview',
            interview_snapshot_id=snapshot.id, snapshot_hash=digest(canonical(snapshot.payload)),
            report_input=frozen, report_input_hash=digest(canonical(frozen)), report_profile=reports.profile(settings),
            logical_turn_id=run_id, turn_number=len(completed)+1, retry_sequence=1, retry_of_run_id=None, retrieval_fallback='none')
    else:
        if previous and previous.status != 'succeeded':
            fail(409, 'INTERVIEW_RETRY_REQUIRED', '上次任务未完成，请显式重试，不能再次提交回答')
        expected = completed[-1].payload['question_id'] if completed else None
        if request.previous_question_id != expected:
            fail(409, 'INTERVIEW_PAIRING_INVALID', '问题已变化，请刷新后回答当前问题')
        if completed and not request.content.strip():
            fail(422, 'INTERVIEW_ANSWER_REQUIRED', '请填写本题回答')
        if not completed and request.content:
            fail(422, 'INTERVIEW_PAIRING_INVALID', '开始面试不提交回答')
        if request.content.strip() in ('结束', '结束面试', '面试结束'):
            fail(409, 'INTERVIEW_REPORT_UNAVAILABLE', '请使用结束并生成报告入口，结束指令不会作为回答')
        if not set(request.project_attachment_ids) <= {m['attachment_id'] for m in snapshot.payload['materials']}:
            fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '项目资料不属于本会话')
        message = ChatMessage(session_id=sid, role='user', content=request.content if completed else '开始资料面试', created_at=now)
        db.add(message); await db.flush()
        user_message_id = message.id
        turn = retrieval.TurnInput(project=request.project, project_attachment_ids=request.project_attachment_ids,
            focus=FOCI[(len(completed)-1) % len(FOCI)] if completed else '自我介绍',
            purpose='question' if completed else 'introduction', previous_question_id=expected,
            answer_id=user_message_id if expected else None)
        context = dict(admission_version='project-run-v1', interview_mode='project', agent_type='interview', interview_snapshot_id=snapshot.id,
            snapshot_hash=digest(canonical(snapshot.payload)), interview_turn=turn.model_dump(),
            logical_turn_id=run_id, turn_number=len(completed)+1, retry_sequence=1,
            retry_of_run_id=None, retrieval_fallback='none')
    answer = ChatMessage(session_id=sid, role='assistant', content='', created_at=now+timedelta(microseconds=1))
    db.add(answer); await db.flush()
    run = ChatRun(id=run_id, user_id=uid, session_id=sid, client_request_id=request.client_request_id,
        request_hash=key, input_json=canonical(context), user_message_id=user_message_id,
        assistant_message_id=answer.id, created_at=now, phase='validating')
    db.add(run)
    (await db.get(ChatSession, sid)).updated_at = now
    await db.flush()
    return run
