import asyncio
import json
import time
import uuid
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, func, select

from app import worker
from app.config import get_settings
from app.deps import get_current_user
from app.main import app
from app.models.chat import ChatMessage
from app.models.chat_run import ChatRun
from app.models.interview import InterviewTurn
from app.models.attachment import Attachment
from app.services import interview_execution as execution, interview_index as indexes
from app.services.attachments.uploads import transaction
from test_interview_retrieval import setup, vector
from test_interview_execution import Events


@pytest.fixture
async def scenario(monkeypatch):
    cfg, uid, files, snap, work, _, _ = await setup()
    cfg.interview_runs_enabled = cfg.chat_runs_enabled = True
    async with transaction() as db:
        await db.execute(delete(ChatRun).where(ChatRun.id == work.run_id))
        await db.execute(delete(ChatMessage).where(ChatMessage.session_id == snap['session_id']))
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uid)
    monkeypatch.setattr(worker, 'get_settings', lambda: cfg)
    monkeypatch.setattr(indexes, 'embed', vector)
    async def model(messages, settings):
        data = json.loads(messages[1]['content'])
        kind = 'introduction' if data['retrieval_state'] == 'retrieval_skipped_introduction' else 'grounded' if data['evidence'] else 'open'
        return {'question':'你负责的项目职责是什么？', 'kind':kind,
                'evidence_ids':[e['evidence_id'] for e in data['evidence'][:1]]}
    monkeypatch.setattr(execution, 'generate', model)
    yield cfg, uid, files, snap
    app.dependency_overrides.pop(get_settings, None)
    app.dependency_overrides.pop(get_current_user, None)


def request(snap, **kwargs):
    return dict(client_request_id=uuid.uuid4().hex, snapshot_id=snap['id'], **kwargs)


async def post(client, snap, body):
    return await client.post(f"/api/interviews/{snap['session_id']}/runs", json=body)


async def execute(run_id):
    # Exercise the actual shared execution branch, without claiming other tests' queued jobs.
    async with transaction() as db:
        run = await db.get(ChatRun, run_id)
        run.status = 'running'; run.attempt = 1; run.worker_id = 'integration'; run.lease_until = int(time.time())+120
    await worker.execute(run, Events())
    async with transaction(write=False) as db:
        return await db.get(ChatRun, run_id)


@pytest.mark.asyncio
async def test_admission_replay_cursor_and_full_worker_followup(async_client, scenario):
    cfg, uid, files, snap = scenario
    body = request(snap)
    responses = await asyncio.gather(post(async_client, snap, body), post(async_client, snap, body))
    assert all(r.status_code == 200 for r in responses)
    assert responses[0].json()['id'] == responses[1].json()['id']
    rid = responses[0].json()['id']
    mismatch = await post(async_client, snap, body | {'project':'changed'})
    assert mismatch.status_code == 409
    assert (await post(async_client, snap, request(snap))).status_code == 409
    first = await execute(rid)
    assert first.status == 'succeeded'
    answer = request(snap, content='我负责订单缓存失效与重试。', previous_question_id=first.assistant_message_id,
                     project='订单', project_attachment_ids=[files[0]])
    second = await post(async_client, snap, answer)
    assert second.status_code == 200
    result = await execute(second.json()['id'])
    assert result.status == 'succeeded'
    async with transaction(write=False) as db:
        turn = await db.scalar(select(InterviewTurn).where(InterviewTurn.run_id == result.id))
        assert turn.payload['query']['answer'] == answer['content']
        assert turn.payload['turn_number'] == 2
        assert {e['attachment_id'] for e in turn.payload['evidence']} == {files[0]}
        assert await db.scalar(select(func.count()).select_from(ChatMessage).where(
            ChatMessage.session_id == snap['session_id'], ChatMessage.role == 'user')) == 2
    assert (await post(async_client, snap, answer | {'client_request_id':uuid.uuid4().hex})).status_code == 409
    restored = await async_client.get(f"/api/interviews/{snap['session_id']}/runs/by-request/{answer['client_request_id']}")
    assert restored.json()['id'] == result.id


@pytest.mark.asyncio
async def test_failed_retrieval_explicit_fallback_and_next_turn_restores_retrieval(async_client, scenario, monkeypatch):
    cfg, uid, files, snap = scenario
    first = await execute((await post(async_client, snap, request(snap))).json()['id'])
    async def broken(*args):
        raise RuntimeError('provider down')
    monkeypatch.setattr(indexes, 'embed', broken)
    body = request(snap, previous_question_id=first.assistant_message_id, content='我负责缓存。',
                   project='订单', project_attachment_ids=[files[0]])
    failed = await execute((await post(async_client, snap, body)).json()['id'])
    assert failed.error_code == 'INTERVIEW_RETRIEVAL_FAILED'
    state = (await async_client.get(f"/api/interviews/{snap['session_id']}/execution")).json()
    assert state['can_fallback'] and state['attempts_remaining'] == 2
    assert (await post(async_client, snap, body | {'client_request_id':uuid.uuid4().hex})).status_code == 409
    retry = request(snap, retry_of_run_id=failed.id, retrieval_fallback='ordinary_once')
    next_run = await post(async_client, snap, retry)
    fallback = await execute(next_run.json()['id'])
    assert fallback.status == 'succeeded' and fallback.user_message_id == failed.user_message_id
    async with transaction(write=False) as db:
        turn = await db.scalar(select(InterviewTurn).where(InterviewTurn.run_id == fallback.id))
        assert turn.payload['retrieval_state'] == 'fallback_ordinary_once' and not turn.payload['evidence']
        assert turn.payload['retry_of_run_id'] == failed.id and turn.payload['retry_sequence'] == 2
        assert turn.payload['logical_turn_id'] == failed.id
    calls = []
    async def recovered(texts, config):
        calls.append(texts)
        return await vector(texts, config)
    monkeypatch.setattr(indexes, 'embed', recovered)
    next_body = request(snap, previous_question_id=fallback.assistant_message_id, content='失败会重试。',
                        project='订单', project_attachment_ids=[files[0]])
    final = await execute((await post(async_client, snap, next_body)).json()['id'])
    assert final.status == 'succeeded' and len(calls) == 1


@pytest.mark.asyncio
async def test_retry_limit_reuses_answer_and_cannot_branch_old_attempt(async_client, scenario):
    cfg, uid, files, snap = scenario
    run = (await post(async_client, snap, request(snap))).json()
    original = run['id']
    async with transaction() as db:
        # A backwards clock correction must not make the root attempt "latest" forever.
        (await db.get(ChatRun, original)).created_at = datetime.now(timezone.utc) + timedelta(days=1)
    for number in range(1, cfg.interview_retrieval.max_attempts + 1):
        await async_client.post(f"/api/chat/runs/{run['id']}/cancel")
        response = await post(async_client, snap, request(snap, retry_of_run_id=run['id']))
        if number == cfg.interview_retrieval.max_attempts:
            assert response.status_code == 409 and response.json()['detail']['code'] == 'INTERVIEW_RETRY_LIMIT'
        else:
            assert response.status_code == 200
            run = response.json()
    assert (await post(async_client, snap, request(snap, retry_of_run_id=original))).status_code == 409
    async with transaction(write=False) as db:
        assert await db.scalar(select(func.count()).select_from(ChatMessage).where(
            ChatMessage.session_id == snap['session_id'], ChatMessage.role == 'user')) == 1


@pytest.mark.asyncio
async def test_disabled_permission_version_and_retry_payload_guards(async_client, scenario):
    cfg, uid, files, snap = scenario
    cfg.interview_runs_enabled = False
    assert (await post(async_client, snap, request(snap))).status_code == 503
    cfg.interview_runs_enabled = True
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id='other')
    assert (await post(async_client, snap, request(snap))).status_code == 404
    app.dependency_overrides.pop(get_current_user)
    assert (await post(async_client, snap, request(snap))).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uid)
    assert (await post(async_client, snap, request(snap, retry_of_run_id='x', content='changed'))).status_code == 422
    assert (await post(async_client, snap, request(snap, retrieval_fallback='ordinary_once'))).status_code == 422
    async with transaction() as db:
        (await db.get(Attachment, files[0])).result_version = 2
    assert (await post(async_client, snap, request(snap))).status_code == 409
    async with transaction(write=False) as db:
        assert await db.scalar(select(func.count()).select_from(ChatRun).where(ChatRun.session_id == snap['session_id'])) == 0


@pytest.mark.asyncio
async def test_generation_failure_cannot_fallback_and_retry_revalidates_version(async_client, scenario, monkeypatch):
    cfg, uid, files, snap = scenario
    async def broken(*args):
        raise RuntimeError('generation unavailable')
    monkeypatch.setattr(execution, 'generate', broken)
    failed = await execute((await post(async_client, snap, request(snap))).json()['id'])
    assert failed.status == 'failed' and failed.phase == 'generating'
    denied = await post(async_client, snap, request(snap, retry_of_run_id=failed.id, retrieval_fallback='ordinary_once'))
    assert denied.status_code == 409 and denied.json()['detail']['code'] == 'INTERVIEW_FALLBACK_NOT_ALLOWED'
    async with transaction() as db:
        (await db.get(Attachment, files[0])).result_version = 2
    assert (await post(async_client, snap, request(snap, retry_of_run_id=failed.id))).status_code == 409


@pytest.mark.asyncio
async def test_closing_execution_gate_keeps_recovery_and_cancellation_available(async_client, scenario, monkeypatch):
    cfg, uid, files, snap = scenario
    body = request(snap)
    row = (await post(async_client, snap, body)).json()
    cfg.interview_runs_enabled = False
    async def forbidden(*args):
        pytest.fail('closed gate started model')
    monkeypatch.setattr(execution, 'generate', forbidden)
    result = await execute(row['id'])
    assert result.status == 'failed' and result.error_code == 'INTERVIEW_DEPENDENCY_UNAVAILABLE'
    state = (await async_client.get(f"/api/interviews/{snap['session_id']}/execution")).json()
    assert not state['enabled'] and state['latest_run']['id'] == row['id']
    recovered = await async_client.get(f"/api/interviews/{snap['session_id']}/runs/by-request/{body['client_request_id']}")
    assert recovered.json()['id'] == row['id']
    assert (await async_client.post(f"/api/chat/runs/{row['id']}/cancel")).status_code == 200
