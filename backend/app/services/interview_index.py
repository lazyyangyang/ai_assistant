"""Bounded SQLite index builds with staged rows, fencing and atomic publication."""
import asyncio
import math
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import and_, delete, inspect, or_, select
from openai import AsyncOpenAI

from app.models.attachment import Attachment, AttachmentSegment
from app.models.interview_index import InterviewIndex, InterviewIndexChunk
from app.services.attachments.uploads import transaction
from app.services.interview_preparation import canonical, digest, fail, material_info


def profile(settings):
    cfg = settings.interview_retrieval
    return dict(strategy="source-slices-v1", version=cfg.version, model=cfg.embedding_model,
        dimensions=cfg.embedding_dimensions, endpoint=settings.embedding_endpoint,
        chunk_characters=cfg.chunk_characters, max_chunks=cfg.index_max_chunks,
        input_bytes=cfg.embedding_input_bytes)


def configured(settings):
    return bool(settings.interview_project_enabled and settings.interview_index_enabled
                and settings.embedding_provider_ready
                and settings.interview_retrieval.embedding_model and settings.interview_retrieval.embedding_dimensions > 0)


async def installed(db):
    conn = await db.connection()
    return await conn.run_sync(lambda c: all(inspect(c).has_table(n) for n in ('interview_indexes', 'interview_index_chunks')))


async def owned(db, uid, aid):
    a = await db.get(Attachment, aid)
    if not a or a.user_id != uid or a.deleted_at is not None:
        fail(404, "INTERVIEW_RESOURCE_UNAVAILABLE", "资料不存在")
    return a


def usable(a, build):
    return a and a.user_id == build.user_id and a.deleted_at is None and a.result_version == build.result_version and material_info(a)['can_prepare']


async def status(db, uid, aid, settings):
    a = await owned(db, uid, aid)
    if not await installed(db):
        return dict(status="not_built", reason="索引数据库尚未准备", id=None)
    build = await db.scalar(select(InterviewIndex).where(InterviewIndex.user_id == uid,
        InterviewIndex.attachment_id == aid, InterviewIndex.result_version == a.result_version,
        InterviewIndex.config_hash == digest(canonical(profile(settings)))))
    if not build:
        previous = await db.scalar(select(InterviewIndex.id).where(InterviewIndex.user_id == uid, InterviewIndex.attachment_id == aid).limit(1))
        return dict(status="stale" if previous else "not_built", id=None, error_code=None)
    state = build.status if usable(a, build) else "stale"
    return dict(id=build.id, status=state, error_code=build.error_code, attempt=build.attempt,
                result_version=build.result_version, chunk_count=build.chunk_count if state == 'ready' else 0)


async def enqueue(db, uid, aid, version, settings, accepted_partial_version=None):
    a = await owned(db, uid, aid)
    if not configured(settings) or not await installed(db):
        fail(503, "INTERVIEW_INDEX_UNAVAILABLE", "索引开关、向量服务、模型、维数或迁移尚未准备")
    if a.result_version != version:
        fail(409, "INTERVIEW_VERSION_CONFLICT", "解析版本已变化")
    if not material_info(a)['can_prepare']:
        fail(409, "INTERVIEW_NOT_READY", "资料解析尚未就绪")
    if a.parse_status == 'partial' and accepted_partial_version != version:
        fail(409, 'INTERVIEW_PARTIAL_NOT_ACCEPTED', '请先确认当前版本的部分解析结果')
    config = profile(settings)
    key = digest(canonical(config))
    build = await db.scalar(select(InterviewIndex).where(InterviewIndex.user_id == uid,
        InterviewIndex.attachment_id == aid, InterviewIndex.result_version == version, InterviewIndex.config_hash == key))
    if not build:
        build = InterviewIndex(user_id=uid, attachment_id=aid, result_version=version,
            config=config, config_hash=key, status='queued', attempt=0, generation=0, chunk_count=0)
        db.add(build)
    elif build.status in ('failed', 'stale'):
        await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id == build.id))
        build.status = 'queued'
        build.attempt = 0
        build.generation += 1
        build.error_code = build.lease_token = build.lease_until = build.manifest_hash = None
        build.chunk_count = 0
    await db.flush()
    return await status(db, uid, aid, settings)


async def read_ready(db, uid, aid, version, settings):
    """Internal retrieval boundary. Never return staged or stale chunks."""
    a = await owned(db, uid, aid)
    if not configured(settings) or a.result_version != version or not material_info(a)['can_prepare']:
        fail(409, 'INTERVIEW_INDEX_NOT_READY', '资料版本或索引配置不可用')
    state = await status(db, uid, aid, settings)
    if state['status'] != 'ready':
        fail(409, 'INTERVIEW_INDEX_NOT_READY', '索引尚未完整发布')
    build = await db.get(InterviewIndex, state['id'])
    rows = list(await db.scalars(select(InterviewIndexChunk).where(InterviewIndexChunk.index_id == build.id)
                                .order_by(InterviewIndexChunk.ordinal)))
    manifest = [{key: getattr(r, key) for key in ('ordinal', 'text', 'text_hash', 'sources', 'vector')} for r in rows]
    if len(rows) != build.chunk_count or digest(canonical(manifest)) != build.manifest_hash:
        fail(409, 'INTERVIEW_INDEX_NOT_READY', '索引完整性校验失败')
    return build.id, manifest


def split_segments(segments, config):
    """Do not merge across sources. Offsets are Unicode characters within each source segment."""
    chunks = []
    for ordinal, segment in enumerate(segments):
        if segment['ordinal'] != ordinal:
            raise ValueError('SOURCE_ORDER_INVALID')
        text = segment['text']
        for start in range(0, len(text), config['chunk_characters']):
            part = text[start:start + config['chunk_characters']]
            if not part.strip():
                continue
            if len(part.encode('utf-8')) > config['input_bytes']:
                raise ValueError('EMBEDDING_INPUT_TOO_LARGE')
            sources = [dict(segment_id=segment['id'], ordinal=ordinal, page=segment['page'],
                section=segment['section'], start=start, end=start + len(part))]
            chunks.append(dict(ordinal=len(chunks), text=part, text_hash=digest(part), sources=sources))
            if len(chunks) > config['max_chunks']:
                raise ValueError('INDEX_CHUNK_LIMIT')
    if not chunks:
        raise ValueError('EMPTY_SOURCE')
    return chunks


def validate_vectors(vectors, count, dimensions):
    if len(vectors) != count:
        raise ValueError('EMBEDDING_COUNT_INVALID')
    for vector in vectors:
        if (len(vector) != dimensions or any(isinstance(v, bool) or not isinstance(v, (int, float))
                or not math.isfinite(v) for v in vector) or not any(v != 0 for v in vector)):
            raise ValueError('EMBEDDING_VECTOR_INVALID')


@dataclass(frozen=True)
class Claim:
    id: str
    token: str
    generation: int


async def claim(settings):
    if not configured(settings):
        return None
    async with transaction() as db:
        now = int(time.time())
        build = await db.scalar(select(InterviewIndex).where(or_(InterviewIndex.status == 'queued',
            and_(InterviewIndex.status == 'building', InterviewIndex.lease_until <= now)))
            .order_by(InterviewIndex.created_at, InterviewIndex.id).limit(1))
        if not build:
            return None
        if not usable(await db.get(Attachment, build.attachment_id), build) or build.config != profile(settings):
            build.status = 'stale'
        elif build.attempt >= settings.interview_retrieval.max_attempts:
            build.status = 'failed'; build.error_code = 'INDEX_ATTEMPTS_EXHAUSTED'
        else:
            build.status = 'building'; build.attempt += 1; build.generation += 1
            build.lease_token = uuid.uuid4().hex
            build.lease_until = now + settings.interview_retrieval.timeout_seconds + 15
            build.error_code = build.manifest_hash = None
            build.chunk_count = 0
            await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id == build.id))
            return Claim(build.id, build.lease_token, build.generation)
        await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id == build.id))
        return None


async def current(db, work):
    b = await db.get(InterviewIndex, work.id)
    if not b or b.status != 'building' or b.lease_token != work.token or b.generation != work.generation or b.lease_until <= time.time():
        return None
    if not usable(await db.get(Attachment, b.attachment_id), b):
        b.status = 'stale'
        await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id == b.id))
        return None
    return b


async def source(db, build):
    rows = list(await db.scalars(select(AttachmentSegment).where(AttachmentSegment.attachment_id == build.attachment_id,
        AttachmentSegment.result_version == build.result_version).order_by(AttachmentSegment.ordinal)))
    data = [{key: getattr(r, key) for key in ('id', 'ordinal', 'page', 'section', 'text')} for r in rows]
    attachment = await db.get(Attachment, build.attachment_id)
    if attachment and isinstance(attachment.coverage.get('characters'), int) and sum(len(r['text']) for r in data) != attachment.coverage['characters']:
        raise ValueError('SOURCE_COVERAGE_INVALID')
    return data, digest(canonical(data))


async def embed(texts, settings):
    cfg = settings.interview_retrieval
    if not settings.embedding_provider_ready:
        raise ValueError('EMBEDDING_PROVIDER_UNCONFIGURED')
    async with AsyncOpenAI(api_key=settings.embedding_key, base_url=settings.embedding_endpoint,
                           timeout=cfg.timeout_seconds, max_retries=0) as client:
        response = await client.embeddings.create(model=cfg.embedding_model, dimensions=cfg.embedding_dimensions,
                                                 input=texts, encoding_format='float')
    rows = sorted(response.data, key=lambda r: r.index)
    if [r.index for r in rows] != list(range(len(texts))):
        raise ValueError('EMBEDDING_COUNT_INVALID')
    return [r.embedding for r in rows]


async def build_index(work, settings, embedder=embed):
    cfg = settings.interview_retrieval
    try:
        async with asyncio.timeout(cfg.index_timeout_seconds):
            async with transaction(write=False) as db:
                build = await current(db, work)
                if not build:
                    return False
                data, content_hash = await source(db, build)
                config = build.config
            chunks = split_segments(data, config)
            manifest = []
            for start in range(0, len(chunks), cfg.embedding_batch_size):
                batch = chunks[start:start + cfg.embedding_batch_size]
                async with transaction() as db:
                    build = await current(db, work)
                    if not build:
                        return False
                    build.lease_until = int(time.time()) + cfg.timeout_seconds + 15
                    build.content_hash = content_hash
                # No database transaction held across the provider call.
                async with asyncio.timeout(cfg.timeout_seconds):
                    vectors = await embedder([c['text'] for c in batch], settings)
                validate_vectors(vectors, len(batch), config['dimensions'])
                async with transaction() as db:
                    if not await current(db, work):
                        return False
                    for chunk, vector in zip(batch, vectors):
                        row = dict(**chunk, vector=vector)
                        manifest.append(row)
                        db.add(InterviewIndexChunk(index_id=work.id, **row))
            async with transaction(write=False) as db:
                build = await current(db, work)
                if not build:
                    return False
                _, current_hash = await source(db, build)
                rows = list(await db.scalars(select(InterviewIndexChunk).where(InterviewIndexChunk.index_id == work.id)
                                            .order_by(InterviewIndexChunk.ordinal)))
                saved = [{key: getattr(r, key) for key in ('ordinal', 'text', 'text_hash', 'sources', 'vector')} for r in rows]
                if current_hash != content_hash or saved != manifest:
                    raise ValueError('INDEX_INTEGRITY_FAILED')
                manifest_hash = digest(canonical(manifest))
            async with transaction() as db:
                build = await current(db, work)
                if not build:
                    return False
                build.manifest_hash = manifest_hash
                build.chunk_count = len(rows)
                build.status = 'ready'
                build.lease_token = build.lease_until = None
                return True
    except Exception as exc:
        # Store only allowlisted codes, never provider exceptions containing document text.
        codes = {'SOURCE_ORDER_INVALID', 'SOURCE_COVERAGE_INVALID', 'EMBEDDING_INPUT_TOO_LARGE', 'INDEX_CHUNK_LIMIT', 'EMPTY_SOURCE',
                 'EMBEDDING_COUNT_INVALID', 'EMBEDDING_VECTOR_INVALID', 'INDEX_INTEGRITY_FAILED'}
        code = str(exc) if isinstance(exc, ValueError) and str(exc) in codes else 'INDEX_BUILD_FAILED'
        async with transaction() as db:
            build = await current(db, work)
            if build:
                await db.execute(delete(InterviewIndexChunk).where(InterviewIndexChunk.index_id == build.id))
                build.status = 'failed' if code in codes or build.attempt >= cfg.max_attempts else 'queued'
                build.error_code = code
                build.lease_token = build.lease_until = None
        return False
