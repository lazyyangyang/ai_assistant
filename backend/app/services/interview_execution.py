"""Project interview execution; SQLite is authoritative, Redis only observes.

Admission remains gated until the project-interview release checks pass.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timezone

from fastapi import HTTPException
from openai import AsyncOpenAI, BadRequestError
from sqlalchemy import inspect, select

from app.models.chat import ChatSession
from app.models.chat_run import ChatRun
from app.models.interview import InterviewTurn, InterviewReport
from app.services import interview_retrieval as retrieval
from app.services import interview_index as indexes
from app.services import interview_reports as reports
from app.services.attachments.uploads import transaction
from app.services.interview_preparation import canonical, digest, fail

log = logging.getLogger(__name__)
ACTIVE_TURNS = ('retrieving', 'prepared', 'submitted')


async def generate(messages, settings):
    """No token events: an unvalidated question must never be published as valid."""
    cfg = settings.interview_retrieval
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            async with AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url,
                                   timeout=cfg.timeout_seconds, max_retries=0) as client:
                result = await client.chat.completions.create(model=cfg.model, messages=messages,
                    max_tokens=cfg.output_tokens, response_format={'type': 'json_object'}, stream=False)
    except BadRequestError as exc:
        if exc.code in ('context_length_exceeded', 'max_tokens_exceeded'):
            fail(422, 'INTERVIEW_BUDGET_EXCEEDED', '提供方拒绝本轮上下文预算')
        raise
    if not result.choices or result.choices[0].finish_reason != 'stop':
        fail(422, 'INTERVIEW_INVALID_QUESTION', '模型输出未完整结束')
    try:
        return json.loads(result.choices[0].message.content or '')
    except (ValueError, TypeError):
        fail(422, 'INTERVIEW_INVALID_QUESTION', '模型输出不是有效 JSON')


async def checkpoint(work, settings, phase=None):
    async with transaction() as db:
        run = await retrieval.fence(db, work)
        run.lease_until = int(time.time()) + settings.run_lease_seconds
        if phase:
            run.phase = phase


async def notify(work, events, event, data, terminal=False):
    # Read the committed snapshot, never send evidence text through Redis.
    async with transaction(write=False) as db:
        run = await db.get(ChatRun, work.run_id)
        if not run or run.attempt != work.attempt or run.worker_id != work.worker_id:
            return
    try:
        async with asyncio.timeout(5):
            await events.publish(run, event, data, terminal=terminal)
    except Exception:
        log.warning('Interview event unavailable: run=%s event=%s', work.run_id, event)


async def drive(factory, work, settings, deadline):
    """Serialize heartbeats with stage work; cancel in-flight I/O before finalizing."""
    await checkpoint(work, settings)
    pending = asyncio.create_task(factory())
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            done, _ = await asyncio.wait({pending}, timeout=min(settings.run_snapshot_seconds, remaining))
            await checkpoint(work, settings)
            if time.monotonic() >= deadline:
                raise TimeoutError()
            if done:
                return pending.result()
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def finalize_failure(work, code, interrupted=False):
    async with transaction() as db:
        run = await db.get(ChatRun, work.run_id)
        if (not run or run.attempt != work.attempt or run.worker_id != work.worker_id
                or run.status != 'running' or (run.lease_until or 0) <= time.time()):
            return
        run.status = 'cancelled' if run.cancel_requested else 'interrupted' if interrupted else 'failed'
        run.error_code = 'INTERVIEW_CANCELLED' if run.cancel_requested else code
        for turn in await db.scalars(select(InterviewTurn).where(InterviewTurn.run_id == run.id,
                InterviewTurn.attempt == work.attempt, InterviewTurn.status.in_((*ACTIVE_TURNS, 'failed')))):
            turn.status, turn.error_code = run.status, run.error_code
        if await reports.installed(db):
            for row in await db.scalars(select(InterviewReport).where(InterviewReport.run_id == run.id,
                InterviewReport.attempt == work.attempt, InterviewReport.status.in_(('preparing', 'prepared', 'scored')))):
                row.status, row.error_code = run.status, run.error_code
        (await db.get(ChatSession, run.session_id)).updated_at = datetime.now(timezone.utc)


async def reconcile(db):
    """Called inside claim's write transaction after expired runs become interrupted."""
    conn = await db.connection()
    if not await conn.run_sync(lambda c: inspect(c).has_table('interview_turns')):
        return
    rows = await db.execute(select(InterviewTurn, ChatRun).join(ChatRun, InterviewTurn.run_id == ChatRun.id)
        .where(InterviewTurn.status.in_(ACTIVE_TURNS), ChatRun.status.in_(('failed', 'cancelled', 'interrupted'))))
    for turn, run in rows:
        turn.status = run.status
        turn.error_code = run.error_code or 'INTERVIEW_CANCELLED'
    if await reports.installed(db):
        for row, run in await db.execute(select(InterviewReport, ChatRun).join(ChatRun, InterviewReport.run_id == ChatRun.id)
            .where(InterviewReport.status.in_(('preparing', 'prepared', 'scored')),
                   ChatRun.status.in_(('failed', 'cancelled', 'interrupted')))):
            row.status, row.error_code = run.status, run.error_code or 'INTERVIEW_CANCELLED'


async def execute(run, events, settings):
    work = retrieval.Work(run.user_id, run.id, run.attempt, run.worker_id)
    deadline = time.monotonic() + settings.run_timeout
    phase = 'validating'
    try:
        await checkpoint(work, settings, phase)
        context = json.loads(run.input_json)
        if context.get('admission_version') and not settings.interview_runs_enabled:
            fail(503, 'INTERVIEW_DEPENDENCY_UNAVAILABLE', '资料面试任务已关闭')
        if context.get('action') == 'report':
            phase = 'feedback'
            if not settings.interview_reports_enabled:
                fail(503, 'INTERVIEW_REPORT_UNAVAILABLE', '资料报告已关闭')
            await checkpoint(work, settings, phase)
            rid, data, score_messages, advice_messages = await reports.prepare(work, settings)
            await notify(work, events, 'status', {'phase': phase, 'report_id': rid})
            scores = await drive(lambda: generate(score_messages, settings), work, settings, deadline) if reports.eligible(data) else {'items': []}
            await reports.save_scores(work, rid, scores, settings)
            phase = 'feedback_context'
            await checkpoint(work, settings, phase)
            await notify(work, events, 'status', {'phase': phase, 'report_id': rid})
            advice = await drive(lambda: generate(advice_messages, settings), work, settings, deadline) if data['evidence'] else {'suggestions': []}
            await reports.commit(work, rid, advice, settings)
            await notify(work, events, 'completed', {'status': 'succeeded', 'report_id': rid}, terminal=True)
            return
        # Dedicated frozen input; never route project snapshots into ordinary/full-text agents.
        if context.get('agent_type') != 'interview' or context.get('end_interview'):
            fail(409, 'INTERVIEW_MODE_CONFLICT', '资料报告必须通过专属报告任务执行')
        request = retrieval.TurnInput.model_validate(context['interview_turn'])
        async with transaction(write=False) as db:
            current = await retrieval.fence(db, work)
            snapshot = await retrieval.validate_snapshot(db, current, settings)
            if context.get('interview_snapshot_id') != snapshot.id:
                fail(409, 'INTERVIEW_INPUT_MISMATCH', '任务与资料快照不匹配')
            if context.get('snapshot_hash') and context['snapshot_hash'] != digest(canonical(snapshot.payload)):
                fail(409, 'INTERVIEW_INPUT_MISMATCH', '任务绑定的资料快照已变化')
        await notify(work, events, 'status', {'phase': phase})
        phase = 'retrieving'
        await checkpoint(work, settings, phase)
        await notify(work, events, 'status', {'phase': phase})
        turn_id = await drive(lambda: retrieval.prepare(work, request, settings, indexes.embed,
            fallback=context.get('retrieval_fallback') == 'ordinary_once'), work, settings, deadline)
        phase = 'evidence_ready'
        await checkpoint(work, settings, phase)
        await notify(work, events, 'status', {'phase': phase, 'turn_id': turn_id})
        # Commit the exact input before dispatch. A crash in this gap is interrupted,
        # never automatically replayed; submitted means dispatch intended, not receipt.
        async with transaction() as db:
            row = await db.get(InterviewTurn, turn_id)
            messages = await retrieval.record_submission(db, work, turn_id, row.payload['input_hash'], settings)
        phase = 'generating'
        await checkpoint(work, settings, phase)
        await notify(work, events, 'status', {'phase': phase, 'turn_id': turn_id})
        value = await drive(lambda: generate(messages, settings), work, settings, deadline)
        await retrieval.commit_question(work, turn_id, value, settings)
        await notify(work, events, 'completed', {'status': 'succeeded', 'turn_id': turn_id}, terminal=True)
    except (Exception, asyncio.CancelledError) as exc:
        code = (exc.detail.get('code') if isinstance(exc, HTTPException) and isinstance(exc.detail, dict)
                else 'INTERVIEW_INTERRUPTED' if isinstance(exc, asyncio.CancelledError)
                else 'INTERVIEW_TIMEOUT' if isinstance(exc, TimeoutError)
                else 'INTERVIEW_REPORT_FAILED' if phase.startswith('feedback')
                else 'INTERVIEW_RETRIEVAL_FAILED' if phase == 'retrieving'
                else 'INTERVIEW_GENERATION_FAILED' if phase == 'generating' else 'INTERVIEW_INPUT_INVALID')
        if phase.startswith('feedback') and code == 'INTERVIEW_INVALID_QUESTION':
            code = 'INTERVIEW_INVALID_REPORT'
        await finalize_failure(work, code, isinstance(exc, asyncio.CancelledError))
        async with transaction(write=False) as db:
            current = await db.get(ChatRun, run.id)
            state = current.status if current else None
        if state in ('failed', 'cancelled', 'interrupted'):
            await notify(work, events, state, {'status': state, 'error_code': current.error_code}, terminal=True)
