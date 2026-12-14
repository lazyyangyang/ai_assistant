import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import worker
from app.models.chat import ChatMessage
from app.models.chat_run import ChatRun
from app.models.interview import InterviewTurn
from app.models.attachment import Attachment
from app.services import interview_execution as execution, interview_index as indexes
from app.services.attachments.uploads import transaction
from test_interview_retrieval import setup, vector


class Events:
    def __init__(self, fail=False, callback=None):
        self.items, self.fail, self.callback = [], fail, callback

    async def publish(self, run, event, data, terminal=False):
        self.items.append((event, data))
        if self.callback:
            await self.callback(run, event, data)
        if self.fail:
            raise ConnectionError('offline')


async def ready(monkeypatch):
    cfg, uid, files, snapshot, work, _, _ = await setup()
    cfg.run_snapshot_seconds = 0.02
    monkeypatch.setattr(worker, 'get_settings', lambda: cfg)
    monkeypatch.setattr(indexes, 'embed', vector)
    async with transaction() as db:
        run = await db.get(ChatRun, work.run_id)
        run.input_json = json.dumps({'interview_mode': 'project', 'agent_type': 'interview',
            'interview_snapshot_id': snapshot['id'], 'interview_turn': {
                'project': '订单', 'project_attachment_ids': [files[0]], 'focus': '一致性'}})
    return cfg, files, run


async def output(messages, settings):
    data = json.loads(messages[1]['content'])
    return {'question': '你如何处理缓存失效失败？', 'kind': 'grounded',
            'evidence_ids': [data['evidence'][0]['evidence_id']]}


async def saved(run):
    async with transaction(write=False) as db:
        return (await db.get(ChatRun, run.id),
                await db.scalar(select(InterviewTurn).where(InterviewTurn.run_id == run.id)),
                (await db.get(ChatMessage, run.assistant_message_id)).content)


@pytest.mark.asyncio
@pytest.mark.parametrize('redis_offline', [False, True])
async def test_project_worker_uses_exact_persisted_messages_and_durable_result(monkeypatch, redis_offline):
    cfg, _, run = await ready(monkeypatch)
    calls = 0
    async def generate(messages, settings):
        nonlocal calls
        calls += 1
        state, turn, text = await saved(run)
        assert state.phase == 'generating' and turn.status == 'submitted' and not text
        assert turn.payload['messages'] == messages
        return await output(messages, settings)
    monkeypatch.setattr(execution, 'generate', generate)
    events = Events(fail=redis_offline)
    await worker.execute(run, events)
    state, turn, text = await saved(run)
    assert state.status == 'succeeded' and turn.status == 'completed'
    assert text == state.result_text == '你如何处理缓存失效失败？'
    assert [d['phase'] for e,d in events.items if e == 'status'] == ['validating', 'retrieving', 'evidence_ready', 'generating']
    assert events.items[-1][0] == 'completed'
    assert all(event != 'token' and 'evidence' not in data for event,data in events.items)
    await worker.execute(run, events)
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['retrieving', 'evidence_ready', 'generating'])
async def test_stop_prevents_following_model_call(monkeypatch, stage):
    _, _, run = await ready(monkeypatch)
    calls = []
    async def model(messages, settings):
        calls.append('model')
        return await output(messages, settings)
    async def stop(current, event, data):
        if data.get('phase') == stage:
            async with transaction() as db:
                (await db.get(ChatRun, run.id)).cancel_requested = True
    monkeypatch.setattr(execution, 'generate', model)
    await worker.execute(run, Events(callback=stop))
    state, turn, text = await saved(run)
    assert state.status == 'cancelled' and not calls and not text
    assert turn is None or turn.status == 'cancelled'


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['embedding', 'generation'])
async def test_inflight_io_cancelled_before_terminal_state(monkeypatch, stage):
    _, _, run = await ready(monkeypatch)
    entered, stopped = asyncio.Event(), asyncio.Event()
    async def blocked(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(indexes if stage == 'embedding' else execution, 'embed' if stage == 'embedding' else 'generate', blocked)
    task = asyncio.create_task(worker.execute(run, Events()))
    await asyncio.wait_for(entered.wait(), 3)
    async with transaction() as db:
        (await db.get(ChatRun, run.id)).cancel_requested = True
    await asyncio.wait_for(task, 3)
    state, turn, text = await saved(run)
    assert stopped.is_set() and state.status == turn.status == 'cancelled' and not text


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['invalid', 'provider', 'version', 'timeout', 'shutdown'])
async def test_failed_generation_retains_evidence_without_publishing_question(monkeypatch, outcome):
    cfg, files, run = await ready(monkeypatch)
    async def model(messages, settings):
        if outcome == 'provider':
            raise RuntimeError('private-provider-body')
        if outcome == 'shutdown':
            raise asyncio.CancelledError()
        if outcome == 'timeout':
            raise TimeoutError()
        if outcome == 'version':
            async with transaction() as db:
                (await db.get(Attachment, files[0])).result_version = 2
            return await output(messages, settings)
        return {'question': '不存在的前提？', 'kind': 'grounded', 'evidence_ids': ['invented']}
    monkeypatch.setattr(execution, 'generate', model)
    await worker.execute(run, Events())
    state, turn, text = await saved(run)
    assert state.status == turn.status == ('interrupted' if outcome == 'shutdown' else 'failed')
    assert turn.payload['evidence'] and not text
    assert 'private-provider-body' not in (state.error_code + json.dumps(turn.payload))


@pytest.mark.asyncio
async def test_claim_reconciles_crash_without_replaying_model(monkeypatch):
    _, _, run = await ready(monkeypatch)
    async def lose(current, event, data):
        if data.get('phase') == 'evidence_ready':
            async with transaction() as db:
                (await db.get(ChatRun, run.id)).lease_until = 1
    await worker.execute(run, Events(callback=lose))
    assert (await saved(run))[1].status == 'prepared'
    assert await worker.claim('next') is None
    state, turn, text = await saved(run)
    assert state.status == turn.status == 'interrupted' and not text
    assert turn.payload['evidence']


@pytest.mark.asyncio
async def test_generation_adapter_disables_retries_and_preserves_input(monkeypatch):
    cfg, _, _ = await ready(monkeypatch)
    calls = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['max_retries'] == 0
            self.chat = SimpleNamespace(completions=self)
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop',
                message=SimpleNamespace(content='{"question":"项目是什么？","kind":"open","evidence_ids":[]}'))])
    monkeypatch.setattr(execution, 'AsyncOpenAI', Client)
    messages = [{'role': 'user', 'content': 'exact input'}]
    result = await execution.generate(messages, cfg)
    assert result['question'] == '项目是什么？'
    assert calls == [dict(model=cfg.interview_retrieval.model, messages=messages,
        max_tokens=cfg.interview_retrieval.output_tokens, response_format={'type':'json_object'}, stream=False)]


@pytest.mark.asyncio
async def test_overall_deadline_cancels_blocked_call(monkeypatch):
    cfg, _, run = await ready(monkeypatch)
    cfg.run_timeout = 0.15
    stopped = asyncio.Event()
    async def blocked(*args):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(indexes, 'embed', blocked)
    await asyncio.wait_for(worker.execute(run, Events()), 3)
    state, turn, text = await saved(run)
    assert stopped.is_set() and state.status == turn.status == 'failed'
    assert state.error_code == 'INTERVIEW_TIMEOUT' and not text


@pytest.mark.asyncio
async def test_partial_project_context_never_falls_back_to_ordinary_generation(monkeypatch):
    _, _, run = await ready(monkeypatch)
    context = json.loads(run.input_json)
    del context['interview_mode']
    del context['interview_turn']
    async with transaction() as db:
        (await db.get(ChatRun, run.id)).input_json = run.input_json = json.dumps(context)
    async def forbidden(*args, **kwargs):
        pytest.fail('project context reached ordinary model')
        yield ''
    monkeypatch.setattr(worker, 'stream_agent_response', forbidden)
    await worker.execute(run, Events())
    state, turn, text = await saved(run)
    assert state.status == 'failed' and state.error_code == 'INTERVIEW_INPUT_INVALID'
    assert turn is None and not text
