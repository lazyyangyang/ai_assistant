"""Provider separation: no network calls and no real credentials."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.config import Settings
from app.interview_contracts import project_capabilities
from app.services import interview_index as indexes, interview_retrieval as retrieval
from app.services.attachments.uploads import transaction
from app.models.interview import InterviewSnapshot
from app.models.chat_run import ChatRun
from tests.test_interview_retrieval import setup


def configuration(**changes):
    return Settings(_env_file=None, openai_base_url='https://chat.invalid/v1',
        openai_api_key='dummy-chat-key', interview_project_enabled=True,
        interview_index_enabled=True, interview_runs_enabled=True, chat_runs_enabled=True,
        interview_retrieval={'model':'chat-model', 'context_tokens':32000,
            'embedding_model':'text-embedding-v4', 'embedding_dimensions':1024}, **changes)


@pytest.mark.asyncio
async def test_sdk_uses_embedding_credentials_only(monkeypatch):
    calls = {}

    class Client:
        def __init__(self, **kwargs):
            calls['client'] = kwargs
            self.embeddings = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls['request'] = kwargs
            return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[1.0]*1024)])

    monkeypatch.setattr(indexes, 'AsyncOpenAI', Client)
    cfg = configuration(embedding_base_url='https://vectors.invalid/v1/', embedding_api_key='dummy-vector-key')
    assert await indexes.embed(['测试'], cfg) == [[1.0]*1024]
    assert calls['client'] == dict(api_key='dummy-vector-key', base_url='https://vectors.invalid/v1',
        timeout=30, max_retries=0)
    assert calls['request'] == dict(model='text-embedding-v4', dimensions=1024,
        input=['测试'], encoding_format='float')
    assert cfg.openai_base_url == 'https://chat.invalid/v1'
    assert cfg.openai_api_key == 'dummy-chat-key'
    assert cfg.interview_retrieval.embedding_batch_size == 10
    assert 'dummy-vector-key' not in repr(cfg)
    assert 'embedding_api_key' not in cfg.model_dump()


@pytest.mark.asyncio
@pytest.mark.parametrize('override', [
    {'embedding_base_url':'https://vectors.invalid/v1'},
    {'embedding_api_key':'dummy-vector-key'},
    {'embedding_base_url':'https://vectors.invalid/v1', 'embedding_api_key':'  '},
])
async def test_partial_override_cannot_use_chat_credentials(monkeypatch, override):
    def forbidden(**kwargs):
        pytest.fail('Partial provider configuration must not create an HTTP client')
    monkeypatch.setattr(indexes, 'AsyncOpenAI', forbidden)
    cfg = configuration(**override)
    assert not indexes.configured(cfg)
    assert not project_capabilities(cfg).enabled
    with pytest.raises(ValueError, match='EMBEDDING_PROVIDER_UNCONFIGURED'):
        await indexes.embed(['测试'], cfg)


def test_shared_provider_compatibility_and_index_identity():
    shared = configuration()
    assert shared.embedding_endpoint == shared.openai_base_url
    assert shared.embedding_key == shared.openai_api_key
    assert indexes.configured(shared)
    independent = configuration(embedding_base_url='https://vectors.invalid/v1', embedding_api_key='dummy-vector-key')
    original = indexes.profile(independent)
    assert original != indexes.profile(shared)
    independent.openai_base_url = 'https://another-chat.invalid/v1'
    independent.embedding_api_key = 'rotated-dummy-vector-key'
    assert indexes.profile(independent) == original
    assert 'key' not in str(original)
    independent.embedding_base_url = 'https://another-vector.invalid/v1'
    assert indexes.profile(independent) != original


@pytest.mark.asyncio
async def test_snapshot_pins_embedding_endpoint_without_key():
    cfg, uid, files, snapshot, work, _, _ = await setup()
    async with transaction(write=False) as db:
        run = await db.get(ChatRun, work.run_id)
        row = await retrieval.validate_snapshot(db, run, cfg)
        assert row.payload['embedding_provider_endpoint'] == cfg.embedding_endpoint
        assert cfg.embedding_key not in str(row.payload)
        cfg.embedding_base_url = 'https://vectors.invalid/v1'
        cfg.embedding_api_key = 'dummy-vector-key'
        with pytest.raises(HTTPException) as exc:
            await retrieval.validate_snapshot(db, run, cfg)
        assert exc.value.detail['code'] == 'INTERVIEW_CONFIG_CHANGED'
    # Older snapshots remain readable but cannot silently use a new provider.
    cfg.embedding_base_url = cfg.embedding_api_key = ''
    async with transaction() as db:
        row = await db.get(InterviewSnapshot, snapshot['id'])
        row.payload = {k:v for k,v in row.payload.items() if k != 'embedding_provider_endpoint'}
    async with transaction(write=False) as db:
        run = await db.get(ChatRun, work.run_id)
        with pytest.raises(HTTPException) as exc:
            await retrieval.validate_snapshot(db, run, cfg)
        assert exc.value.detail['code'] == 'INTERVIEW_CONFIG_CHANGED'
