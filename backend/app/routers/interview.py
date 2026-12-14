"""Authenticated project-interview capability discovery."""
from fastapi import APIRouter, Depends, Response, Query, HTTPException
from types import SimpleNamespace
import json
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.config import Settings, get_settings
from app.deps import get_current_user
from app.interview_contracts import InterviewCapabilities, project_capabilities
from app.interview_contracts import InterviewPreparationRequest
from app.database import get_db
from app.models.attachment import Attachment
from app.models.interview import InterviewSnapshot, InterviewTurn, InterviewReport
from app.models.chat import ChatSession, SessionStatus
from sqlalchemy import inspect
from app.services import interview_preparation as preparation
from app.routers.chat_runs import begin_task_write, serialize_run
from app.models.chat_run import ChatRun
from app.services import interview_runs as runs, interview_retrieval as retrieval
from app.services import interview_reports as reports
from app.services.sqlite_errors import is_sqlite_busy
from app.schemas import AttachmentCapabilities, AttachmentFormat
from app.services import interview_index as indexes
from pydantic import BaseModel, Field, ConfigDict

router = APIRouter(prefix="/api/interviews", tags=["interviews"], dependencies=[Depends(get_current_user)])


@router.post('/{session_id}/runs')
async def submit_project_run(session_id: str, body: runs.ProjectRunRequest, response: Response,
                             user=Depends(get_current_user), db=Depends(get_db), settings: Settings = Depends(get_settings)):
    response.headers['Cache-Control'] = 'no-store'
    uid = user.id
    try:
        await begin_task_write(db)
        run = await runs.admit(db, uid, session_id, body, settings)
        result = serialize_run(run)
        await db.commit()
        return result
    except OperationalError as exc:
        if is_sqlite_busy(exc):
            preparation.fail(503, 'INTERVIEW_DATABASE_BUSY', '数据库忙，请使用原请求重试')
        raise
    finally:
        await db.rollback()


@router.get('/{session_id}/runs/by-request/{request_id}')
async def project_run_by_request(session_id: str, request_id: str, response: Response,
                                 user=Depends(get_current_user), db=Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    await runs.owned_snapshot(db, user.id, session_id)
    row = await db.scalar(select(ChatRun).where(ChatRun.session_id == session_id, ChatRun.user_id == user.id,
                                               ChatRun.client_request_id == request_id))
    return serialize_run(row) if row else None


@router.get('/{session_id}/execution')
async def project_execution(session_id: str, response: Response, user=Depends(get_current_user),
                            db=Depends(get_db), settings: Settings = Depends(get_settings)):
    response.headers['Cache-Control'] = 'no-store'
    snapshot = await runs.owned_snapshot(db, user.id, session_id)
    caps = project_capabilities(settings)
    schema_ready = await runs.installed(db)
    enabled, reason = caps.enabled and schema_ready, caps.reason
    if caps.enabled and not schema_ready:
        reason = '资料任务数据库尚未准备'
    if enabled:
        try:
            await retrieval.validate_snapshot(db, SimpleNamespace(user_id=user.id, session_id=session_id), settings)
            for source in snapshot.payload['materials']:
                state = await indexes.status(db, user.id, source['attachment_id'], settings)
                if state['status'] != 'ready':
                    preparation.fail(409, 'INTERVIEW_INDEX_NOT_READY', '请先完成全部资料索引')
        except HTTPException as exc:
            enabled, reason = False, exc.detail['message']
    row = await runs.latest(db, user.id, session_id)
    context = json.loads(row.input_json) if row else {}
    remaining = max(0, settings.interview_retrieval.max_attempts - context.get('retry_sequence', 1)) if row else 0
    action = context.get('action', 'question')
    session = await db.get(ChatSession, session_id)
    report_enabled = bool(caps.enabled and schema_ready and settings.interview_reports_enabled
                          and await reports.installed(db) and session.status == SessionStatus.ACTIVE)
    if action == 'report':
        enabled = report_enabled and context.get('report_profile') == reports.profile(settings)
        reason = '报告已完成' if session.status == SessionStatus.COMPLETED else '问答已冻结，可恢复或重试报告' if enabled else '报告不可继续执行，请核对开关与原模型配置'
    question = await db.scalar(select(InterviewTurn).where(InterviewTurn.snapshot_id == snapshot.id,
        InterviewTurn.status == 'completed').order_by(InterviewTurn.payload['turn_number'].as_integer().desc()).limit(1)) if schema_ready else None
    return dict(enabled=enabled, reason=reason, latest_run=serialize_run(row) if row else None,
        action=action, report_enabled=report_enabled, last_question_id=question.payload['question_id'] if question else None,
        can_retry=bool(enabled and row and row.status in runs.RETRYABLE and remaining),
        can_fallback=bool(enabled and remaining and runs.fallback_allowed(row)), attempts_remaining=remaining,
        project=context.get('interview_turn', {}).get('project'),
        project_attachment_ids=context.get('interview_turn', {}).get('project_attachment_ids', []))


@router.get('/{session_id}/report')
async def read_report(session_id: str, response: Response, user=Depends(get_current_user), db=Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    snapshot = await runs.owned_snapshot(db, user.id, session_id)
    if not await reports.installed(db):
        return {'status': 'unavailable', 'result': None, 'run_id': None, 'error_code': None, 'invalid_material_ids': []}
    run = await db.scalar(select(ChatRun).where(ChatRun.session_id == session_id, ChatRun.user_id == user.id,
        func.json_extract(ChatRun.input_json, '$.action') == 'report').order_by(
        func.json_extract(ChatRun.input_json, '$.retry_sequence').desc(), ChatRun.created_at.desc()).limit(1))
    row = await db.scalar(select(InterviewReport).where(InterviewReport.run_id == run.id)
                          .order_by(InterviewReport.attempt.desc()).limit(1)) if run else None
    return dict(status=run.status if run else 'not_requested', run_id=run.id if run else None,
        error_code=run.error_code if run else None, report_id=row.id if row else None,
        result=row.payload.get('result') if row and row.status == 'completed' else None,
        invalid_material_ids=(await preparation.snapshot_response(db, snapshot))['invalid_material_ids'])


@router.get('/{session_id}/turns')
async def turns(session_id: str, response: Response, offset: int = Query(0, ge=0),
                user=Depends(get_current_user), db=Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    if not await preparation.installed(db):
        preparation.fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '会话不存在')
    snapshot = await db.scalar(select(InterviewSnapshot).where(InterviewSnapshot.session_id == session_id,
                                                            InterviewSnapshot.user_id == user.id))
    if not snapshot:
        preparation.fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '会话不存在')
    conn = await db.connection()
    if not await conn.run_sync(lambda c: inspect(c).has_table('interview_turns')):
        return {'items': [], 'next_offset': None}
    records = list(await db.scalars(select(InterviewTurn).where(InterviewTurn.snapshot_id == snapshot.id)
        .order_by(InterviewTurn.created_at, InterviewTurn.id).offset(offset).limit(21)))
    invalid = (await preparation.snapshot_response(db, snapshot))['invalid_material_ids']
    return {'items': [dict(id=r.id, run_id=r.run_id, attempt=r.attempt, status=r.status,
        turn_number=r.payload.get('turn_number'), question_id=r.payload.get('question_id'), created_at=r.created_at,
        error_code=r.error_code, retrieval_state=r.payload.get('retrieval_state'),
        sources=[{key: e.get(key) for key in ('evidence_id', 'attachment_id', 'filename', 'result_version', 'sources', 'state')}
                 | {'cited': e['evidence_id'] in r.payload.get('cited_evidence_ids', [])}
                 for e in r.payload.get('evidence', [])],
        result=r.payload.get('result'), invalid_material_ids=invalid) for r in records[:20]],
        'next_offset': offset + 20 if len(records)>20 else None}


@router.get('/{session_id}/turns/{turn_id}/evidence')
async def evidence(session_id: str, turn_id: str, response: Response, user=Depends(get_current_user), db=Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    conn = await db.connection()
    if not await conn.run_sync(lambda c: inspect(c).has_table('interview_turns')):
        preparation.fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '证据不存在')
    record = (await db.execute(select(InterviewTurn, InterviewSnapshot).join(InterviewSnapshot,
        InterviewTurn.snapshot_id == InterviewSnapshot.id).where(InterviewTurn.id == turn_id,
        InterviewSnapshot.user_id == user.id, InterviewSnapshot.session_id == session_id))).first()
    if not record:
        preparation.fail(404, 'INTERVIEW_RESOURCE_UNAVAILABLE', '证据不存在')
    turn, snapshot = record
    return dict(id=turn.id, run_id=turn.run_id, attempt=turn.attempt, status=turn.status, error_code=turn.error_code, payload=turn.payload,
                invalid_material_ids=(await preparation.snapshot_response(db, snapshot))['invalid_material_ids'])


class IndexRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    result_version: int = Field(ge=1)
    accepted_partial_version: int | None = Field(default=None, ge=1)


@router.get('/materials/{attachment_id}/index')
async def index_status(attachment_id: str, response: Response, user=Depends(get_current_user),
                       db=Depends(get_db), settings: Settings = Depends(get_settings)):
    response.headers['Cache-Control'] = 'no-store'
    return await indexes.status(db, user.id, attachment_id, settings)


@router.post('/materials/{attachment_id}/index/retry')
async def index_retry(attachment_id: str, body: IndexRequest, response: Response, user=Depends(get_current_user),
                      db=Depends(get_db), settings: Settings = Depends(get_settings)):
    uid = user.id
    response.headers['Cache-Control'] = 'no-store'
    try:
        await begin_task_write(db)
        result = await indexes.enqueue(db, uid, attachment_id, body.result_version, settings, body.accepted_partial_version)
        await db.commit()
        return result
    except OperationalError as exc:
        if is_sqlite_busy(exc):
            preparation.fail(503, 'INTERVIEW_INDEX_UNAVAILABLE', '数据库忙，请稍后重试')
        raise
    finally:
        await db.rollback()


@router.get("/upload-capabilities", response_model=AttachmentCapabilities)
async def upload_capabilities(response: Response, settings: Settings = Depends(get_settings)):
    response.headers["Cache-Control"] = "no-store"
    enabled = settings.interview_project_enabled and settings.chat_attachments_enabled
    return AttachmentCapabilities(enabled=enabled, limits=settings.attachment_limits,
        formats=[AttachmentFormat(extension=ext, enabled=enabled,
            reason=None if enabled else "项目资料上传尚未启用") for ext in ("txt", "md", "pdf", "docx")],
        parse_modes=["text"] if enabled else [], context_modes=[])


@router.get("/preparations/by-request/{request_id}")
async def by_request(request_id: str, response: Response, user=Depends(get_current_user), db=Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if not await preparation.installed(db):
        preparation.fail(503, "INTERVIEW_DEPENDENCY_UNAVAILABLE", "面试快照数据库尚未准备")
    record = await db.scalar(select(InterviewSnapshot).where(InterviewSnapshot.user_id == user.id,
        InterviewSnapshot.client_request_id == request_id))
    # Absence is not permission to resend: the client must retain the original request ID.
    return await preparation.snapshot_response(db, record) if record else None


@router.get("/capabilities", response_model=InterviewCapabilities)
async def capabilities(response: Response, settings: Settings = Depends(get_settings), db=Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    result = project_capabilities(settings)
    if result.preparation_enabled and not await preparation.installed(db):
        result.preparation_enabled = False
        result.enabled = False
        result.code = 'INTERVIEW_DEPENDENCY_UNAVAILABLE'
        result.reason = "面试快照数据库尚未准备"
    if result.enabled and not await runs.installed(db):
        result.enabled = False
        result.code = 'INTERVIEW_DEPENDENCY_UNAVAILABLE'
        result.reason = '资料任务数据库尚未准备'
    return result


@router.get("/materials")
async def materials(response: Response, offset: int = Query(0, ge=0), user=Depends(get_current_user), db=Depends(get_db), settings: Settings = Depends(get_settings)):
    response.headers["Cache-Control"] = "no-store"
    rows = list(await db.scalars(select(Attachment).where(Attachment.user_id == user.id,
        Attachment.deleted_at.is_(None)).order_by(Attachment.created_at.desc(), Attachment.id).offset(offset).limit(51)))
    items = []
    for a in rows[:50]:
        state = await indexes.status(db, user.id, a.id, settings)
        items.append(preparation.material_info(a) | {'index_status': state['status'],
            'index_error': state.get('error_code'), 'can_build_index': indexes.configured(settings) and preparation.material_info(a)['can_prepare']})
    return {"items": items, "next_offset": offset + 50 if len(rows) > 50 else None}


@router.post("/preparations")
async def prepare(body: InterviewPreparationRequest, response: Response, user=Depends(get_current_user),
                  db=Depends(get_db), settings: Settings = Depends(get_settings)):
    response.headers["Cache-Control"] = "no-store"
    if not settings.interview_project_enabled:
        preparation.fail(503, "INTERVIEW_PROJECT_DISABLED", "项目资料面试尚未启用")
    uid = user.id
    try:
        await begin_task_write(db)
        if not await preparation.installed(db):
            preparation.fail(503, "INTERVIEW_DEPENDENCY_UNAVAILABLE", "面试快照数据库尚未准备")
        result = await preparation.create_snapshot(db, uid, body, settings)
        await db.commit()
        return result
    except OperationalError as exc:
        if is_sqlite_busy(exc):
            preparation.fail(503, "INTERVIEW_DEPENDENCY_UNAVAILABLE", "数据库忙，请使用同一请求重试")
        raise
    finally:
        await db.rollback()


@router.get("/{session_id}/snapshot")
async def snapshot(session_id: str, response: Response, user=Depends(get_current_user), db=Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if not await preparation.installed(db):
        preparation.fail(404, "INTERVIEW_RESOURCE_UNAVAILABLE", "资料不存在")
    record = await db.scalar(select(InterviewSnapshot).where(InterviewSnapshot.session_id == session_id,
                                                            InterviewSnapshot.user_id == user.id))
    if not record:
        preparation.fail(404, "INTERVIEW_RESOURCE_UNAVAILABLE", "资料不存在")
    return await preparation.snapshot_response(db, record)
