import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, func
from app.config import Settings
from app.database import async_session_factory
from app.models.user import User
from app.models.attachment import Attachment, AttachmentSegment
from app.models.interview_index import InterviewIndex, InterviewIndexChunk
from app.services import interview_index as indexes
from app.services.attachments.uploads import transaction


def settings(**changes):
    return Settings(_env_file=None, interview_project_enabled=True, interview_index_enabled=True,
        interview_retrieval={'embedding_model': 'fake', 'embedding_dimensions': 2,
            'chunk_characters': 128, 'embedding_batch_size': 1, **changes})


async def setup_build(config=None):
    config = config or settings()
    key = uuid.uuid4().hex
    async with async_session_factory() as db:
        user = User(username=key, email=key+'@test.com', hashed_password='fake')
        db.add(user); await db.flush()
        a = Attachment(user_id=user.id, filename='sample.pdf', sha256='a'*64, size_bytes=100,
            upload_status='uploaded', parse_status='ready', result_version=1, warnings=[], coverage={'characters':300})
        db.add(a); await db.flush()
        for ordinal, page in enumerate((1, 2)):
            db.add(AttachmentSegment(attachment_id=a.id, result_version=1, ordinal=ordinal, page=page,
                section=None, text=('中' if ordinal == 0 else '文')*150, token_estimate=450, warnings=[]))
        await db.commit()
        uid, aid = user.id, a.id
    async with transaction() as db:
        first = await indexes.enqueue(db, uid, aid, 1, config)
        second = await indexes.enqueue(db, uid, aid, 1, config)
        assert first['id'] == second['id']
    return config, uid, aid, first['id']


async def vectors(texts, config):
    return [[1.0, 0.5] for _ in texts]


def test_source_mapping_and_limits():
    config = indexes.profile(settings())
    chunks = indexes.split_segments([dict(id='s1', ordinal=0, page=1, section=None, text='中'*150),
        dict(id='s2', ordinal=1, page=None, section='表格第 1 行', text='正文')], config)
    assert [c['sources'][0]['page'] for c in chunks] == [1, 1, None]
    assert chunks[1]['sources'][0]['start'] == 128 and chunks[1]['sources'][0]['end'] == 150
    assert chunks[2]['sources'][0]['section'] == '表格第 1 行'
    assert ''.join(c['text'] for c in chunks) == '中'*150+'正文'
    with pytest.raises(ValueError, match='INDEX_CHUNK_LIMIT'):
        indexes.split_segments([dict(id='s', ordinal=0, page=None, section=None, text='x'*300)], config | {'max_chunks':1})


@pytest.mark.parametrize('vector', [[0.0,0.0], [float('nan'),1], [1], [True,1], [float('inf'),1]])
def test_vectors_are_validated(vector):
    with pytest.raises(ValueError):
        indexes.validate_vectors([vector], 1, 2)


@pytest.mark.asyncio
async def test_atomic_publication_and_no_lock_during_embedding():
    config, uid, aid, bid = await setup_build()
    work = await indexes.claim(config)
    assert work.id == bid
    calls = 0
    async def observe(texts, cfg):
        nonlocal calls
        # A separate writer succeeds during the provider call.
        async with transaction() as db:
            state = await indexes.status(db, uid, aid, cfg)
            assert state['status'] == 'building' and state['chunk_count'] == 0
            from fastapi import HTTPException
            with pytest.raises(HTTPException):
                await indexes.read_ready(db, uid, aid, 1, cfg)
            assert await db.scalar(select(func.count()).select_from(InterviewIndexChunk).where(InterviewIndexChunk.index_id == bid)) == calls
        calls += 1
        return await vectors(texts, cfg)
    assert await indexes.build_index(work, config, observe)
    async with transaction(write=False) as db:
        state = await indexes.status(db, uid, aid, config)
        assert state['status'] == 'ready' and state['chunk_count'] == 4
        build = await db.get(InterviewIndex, bid)
        assert build.content_hash and build.manifest_hash
        ready_id, chunks = await indexes.read_ready(db, uid, aid, 1, config)
        assert ready_id == bid and len(chunks) == 4
        assert (await indexes.status(db, uid, aid, settings(version='new')))['status'] == 'stale'


@pytest.mark.asyncio
async def test_fencing_expired_worker_and_restart():
    config, uid, aid, bid = await setup_build()
    old = await indexes.claim(config)
    async with transaction() as db:
        (await db.get(InterviewIndex, bid)).lease_until = int(time.time())-1
    new = await indexes.claim(config)
    assert new.generation > old.generation
    assert not await indexes.build_index(old, config, vectors)
    assert await indexes.build_index(new, config, vectors)


@pytest.mark.asyncio
async def test_reparse_during_provider_call_cannot_publish():
    config, uid, aid, bid = await setup_build()
    async def change(texts, cfg):
        async with transaction() as db:
            (await db.get(Attachment, aid)).result_version = 2
        return await vectors(texts, cfg)
    assert not await indexes.build_index(await indexes.claim(config), config, change)
    async with transaction(write=False) as db:
        assert (await db.get(InterviewIndex, bid)).status == 'stale'
        assert await db.scalar(select(func.count()).select_from(InterviewIndexChunk).where(InterviewIndexChunk.index_id == bid)) == 0


@pytest.mark.asyncio
async def test_failure_cleans_staging_and_explicit_retry_is_idempotent():
    config, uid, aid, bid = await setup_build()
    calls = 0
    async def invalid(texts, cfg):
        nonlocal calls
        calls += 1
        return await vectors(texts, cfg) if calls == 1 else [[float('nan'), 1]]
    assert not await indexes.build_index(await indexes.claim(config), config, invalid)
    async with transaction() as db:
        build = await db.get(InterviewIndex, bid)
        assert build.status == 'failed' and build.error_code == 'EMBEDDING_VECTOR_INVALID'
        assert await db.scalar(select(func.count()).select_from(InterviewIndexChunk).where(InterviewIndexChunk.index_id == bid)) == 0
        assert (await indexes.enqueue(db, uid, aid, 1, config))['id'] == bid
    assert await indexes.build_index(await indexes.claim(config), config, vectors)


@pytest.mark.asyncio
async def test_cancellation_leaves_unpublished_work_for_takeover():
    config, uid, aid, bid = await setup_build()
    entered = asyncio.Event()
    async def blocked(texts, cfg):
        entered.set()
        await asyncio.Future()
    task = asyncio.create_task(indexes.build_index(await indexes.claim(config), config, blocked))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with transaction() as db:
        b = await db.get(InterviewIndex, bid)
        assert b.status == 'building' and b.manifest_hash is None
        b.lease_until = int(time.time())-1
    assert await indexes.build_index(await indexes.claim(config), config, vectors)


@pytest.mark.asyncio
async def test_bounded_failures_do_not_store_provider_text():
    config, uid, aid, bid = await setup_build(settings(max_attempts=2))
    async def broken(texts, cfg):
        raise RuntimeError('SECRET-DOCUMENT-CONTENT')
    for _ in range(2):
        assert not await indexes.build_index(await indexes.claim(config), config, broken)
    assert await indexes.claim(config) is None
    async with transaction(write=False) as db:
        b = await db.get(InterviewIndex, bid)
        assert b.status == 'failed' and b.attempt == 2 and b.error_code == 'INDEX_BUILD_FAILED'


@pytest.mark.asyncio
async def test_missing_source_text_is_not_published():
    from sqlalchemy import delete
    config, uid, aid, bid = await setup_build()
    async with transaction() as db:
        await db.execute(delete(AttachmentSegment).where(AttachmentSegment.attachment_id == aid, AttachmentSegment.ordinal == 1))
    calls = 0
    async def forbidden(texts, cfg):
        nonlocal calls
        calls += 1
        return await vectors(texts, cfg)
    assert not await indexes.build_index(await indexes.claim(config), config, forbidden)
    assert calls == 0
    async with transaction(write=False) as db:
        assert (await db.get(InterviewIndex, bid)).error_code == 'SOURCE_COVERAGE_INVALID'


@pytest.mark.asyncio
async def test_sqlite_index_storage_sample():
    """Small synthetic storage sample, not a provider/production capacity benchmark."""
    config, uid, aid, bid = await setup_build(settings(embedding_dimensions=128, embedding_batch_size=16))
    async with transaction() as db:
        segments = list(await db.scalars(select(AttachmentSegment).where(AttachmentSegment.attachment_id == aid)))
        for segment in segments:
            segment.text = '项目资料' * 2048
        (await db.get(Attachment, aid)).coverage = {'characters': 16384}
    async def sample_vectors(texts, cfg):
        return [[1 / 128] * 128 for _ in texts]
    started = time.perf_counter()
    assert await indexes.build_index(await indexes.claim(config), config, sample_vectors)
    build_seconds = time.perf_counter() - started
    started = time.perf_counter()
    async with transaction(write=False) as db:
        _, chunks = await indexes.read_ready(db, uid, aid, 1, config)
    assert len(chunks) == 128
    print(f'INDEX_STORAGE_SAMPLE chunks=128 dimensions=128 build_seconds={build_seconds:.4f} read_verify_seconds={time.perf_counter()-started:.4f}')


@pytest.mark.asyncio
async def test_api_permissions_and_version(async_client, monkeypatch):
    monkeypatch.setenv('INTERVIEW_PROJECT_ENABLED', 'true')
    monkeypatch.setenv('INTERVIEW_INDEX_ENABLED', 'true')
    monkeypatch.setenv('INTERVIEW_RETRIEVAL', '{"embedding_model":"fake","embedding_dimensions":2}')
    config, uid, aid, bid = await setup_build()
    assert (await async_client.get(f'/api/interviews/materials/{aid}/index')).status_code == 401
    # Override authentication only: exercise real ASGI routing and temporary database ownership checks.
    from app.main import app
    from app.deps import get_current_user
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id='other')
    try:
        assert (await async_client.get(f'/api/interviews/materials/{aid}/index')).status_code == 404
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uid)
        assert (await async_client.post(f'/api/interviews/materials/{aid}/index/retry', json={'result_version':2})).status_code == 409
        assert (await async_client.get(f'/api/interviews/materials/{aid}/index')).status_code == 200
        async with transaction() as db:
            (await db.get(Attachment, aid)).parse_status = 'partial'
        assert (await async_client.post(f'/api/interviews/materials/{aid}/index/retry', json={'result_version':1})).status_code == 409
    finally:
        app.dependency_overrides.pop(get_current_user)


def test_index_migration(tmp_path, monkeypatch):
    import sqlite3
    from alembic import command
    from alembic.config import Config
    path = tmp_path / 'indexes.db'
    monkeypatch.setenv('DATABASE_URL', f'sqlite+aiosqlite:///{path.as_posix()}')
    config = Config('alembic.ini')
    command.upgrade(config, 'a016_interview_snapshots')
    command.upgrade(config, 'head')
    command.downgrade(config, 'a016_interview_snapshots')
    command.upgrade(config, 'head')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO interview_indexes(id,user_id,attachment_id,result_version,config_hash,config,status,attempt,generation,chunk_count) VALUES ('i','u','a',1,'h','{}','queued',0,0,0)")
    with pytest.raises(RuntimeError, match='Refusing'):
        command.downgrade(config, 'a016_interview_snapshots')
