import asyncio
import hashlib
import uuid

import pytest
from sqlalchemy import select, update

from app.database import engine
from app.models.attachment import AttachmentJob, AttachmentUpload


API = "/api/attachments/uploads"


def sha(data):
    return hashlib.sha256(data).hexdigest()


async def login(client):
    name = uuid.uuid4().hex
    credentials = {"email": name + "@example.com", "password": "test-password"}
    assert (await client.post("/api/auth/register", json={"username": name, **credentials})).status_code == 201
    token = (await client.post("/api/auth/login", json=credentials)).json()["access_token"]
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def setup_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", "true")
    monkeypatch.setenv("ATTACHMENT_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("ATTACHMENT_LIMITS", '{"chunk_bytes":3,"user_bytes":5}')
    return {"client_upload_id": "client", "filename": "test.md", "size_bytes": 5, "sha256": sha(b"abcde")}


@pytest.mark.asyncio
async def test_doc_worker_publishes_versioned_partial_preview(async_client, setup_upload, monkeypatch):
    from app.config import get_settings
    from app.workers import attachments

    setup_upload.update(filename="样例.DOC", declared_media_type="application/msword")
    auth = await login(async_client)
    assert (await async_client.post(API, headers=auth, json=setup_upload)).status_code == 415
    image = "sha256:" + "a" * 64
    monkeypatch.setenv("ATTACHMENT_DOC_IMAGE", image)

    def converter(path, configured_image, *, timeout, max_bytes):
        assert path.read_bytes() == b"abcde" and configured_image == image
        return "求职经历"

    monkeypatch.setattr(attachments, "convert_doc", converter)
    owner, _, key = await enqueue(async_client, setup_upload)
    assert await attachments.run_one(get_settings(), "finalize")
    assert await attachments.run_one(get_settings(), "parse")
    endpoint = "/api/attachments/" + key
    meta = (await async_client.get(endpoint, headers=owner)).json()
    assert (meta["parse_status"], meta["result_version"]) == ("partial", 1)
    assert meta["warnings"]
    preview = (await async_client.get(endpoint + "/preview", headers=owner)).json()
    assert preview["segments"][0]["text"] == "求职经历"


@pytest.mark.asyncio
async def test_chunk_body_does_not_hold_a_database_connection(async_client, setup_upload):
    auth = await login(async_client)
    init = await async_client.post(API, headers=auth, json=setup_upload)
    upload_id = init.json()["upload_id"]
    idle = engine.pool.checkedout()

    async def body():
        assert engine.pool.checkedout() == idle
        yield b"abc"

    result = await async_client.put(f"{API}/{upload_id}/chunks/0", content=body(), headers={
        **auth, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha(b"abc")})
    assert result.status_code == 200


@pytest.mark.asyncio
async def test_upload_lifecycle(async_client, setup_upload, db_session, tmp_path):
    client = async_client
    auth, other = await login(client), await login(client)
    body = setup_upload
    init = await client.post(API, headers=auth, json=body)
    assert init.status_code == 201
    upload = init.json()
    url = API + "/" + upload["upload_id"]
    assert (await client.get(API, headers=auth)).json() == [upload]
    assert (await client.get(API, headers=other)).json() == []
    assert (await client.post(API, headers=auth, json=body)).json() == upload
    assert (await client.post(API, headers=auth, json={**body, "filename": "new.md"})).status_code == 409
    for method, suffix in [("get", ""), ("post", "/complete"), ("delete", ""), ("put", "/chunks/0")]:
        assert (await getattr(client, method)(url + suffix, headers=other)).status_code == 404

    async def put(index, data, checksum=None):
        return await client.put(f"{url}/chunks/{index}", content=data, headers={
            **auth, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum or sha(data)})

    assert (await put(0, b"abcd")).status_code == 413
    assert (await put(0, b"abc", sha(b"bad"))).status_code == 422
    copies = await asyncio.gather(put(1, b"de"), put(1, b"de"))
    assert all(r.json()["confirmed_bytes"] == 2 for r in copies)
    assert (await put(1, b"xx")).status_code == 409
    missing = await client.post(url + "/complete", headers=auth)
    assert missing.status_code == 409
    assert missing.json()["details"]["missing_indices"] == [0]
    assert (await put(0, b"abc")).json()["confirmed_bytes"] == 5
    done = await asyncio.gather(*(client.post(url+"/complete", headers=auth) for _ in range(2)))
    assert all(r.status_code == 202 and r.json()["state"] == "verifying" for r in done)
    assert (await put(0, b"abc")).status_code == 409
    assert (tmp_path / upload["attachment_id"] / "chunk-0").read_bytes() == b"abc"
    assert (await client.delete(url, headers=auth)).status_code == 204
    assert (await client.delete(url, headers=auth)).status_code == 204
    assert (await put(0, b"abc")).status_code == 409
    assert not list(tmp_path.rglob("chunk-*"))
    jobs = (await db_session.scalars(select(AttachmentJob).where(
        AttachmentJob.attachment_id == upload["attachment_id"]))).all()
    assert [j.status for j in jobs] == ["canceled"]


@pytest.mark.asyncio
async def test_quota_race_and_expiry(async_client, setup_upload, db_session):
    auth = await login(async_client)
    results = await asyncio.gather(*(async_client.post(API, headers=auth, json={
        **setup_upload, "client_upload_id": key}) for key in ("one", "two")))
    assert sorted(r.status_code for r in results) == [201, 413]
    upload_id = next(r.json()["upload_id"] for r in results if r.status_code == 201)
    await db_session.execute(update(AttachmentUpload).where(AttachmentUpload.id == upload_id).values(expires_at=1))
    await db_session.commit()
    assert (await async_client.get(API + "/" + upload_id, headers=auth)).status_code == 410
    assert (await async_client.post(API, headers=auth, json=setup_upload)).status_code == 201


@pytest.mark.asyncio
async def test_invalid_init_and_disabled(async_client, setup_upload, monkeypatch):
    auth = await login(async_client)
    for change, expected in [({"filename": "file.doc"}, 415), ({"size_bytes": 0}, 422),
                             ({"declared_media_type": "image/png"}, 415)]:
        response = await async_client.post(API, headers=auth, json={**setup_upload, **change})
        assert response.status_code == expected
        assert response.json()["request_id"]
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", "false")
    assert (await async_client.post(API, headers=auth, json=setup_upload)).status_code == 503


async def enqueue(client, body):
    auth = await login(client)
    upload = (await client.post(API, headers=auth, json=body)).json()
    url = API + "/" + upload["upload_id"]
    for i, part in enumerate((b"abc", b"de")):
        r = await client.put(f"{url}/chunks/{i}", content=part, headers={
            **auth, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha(part)})
        assert r.status_code == 200
    assert (await client.post(url+"/complete", headers=auth)).status_code == 202
    return auth, url, upload["attachment_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [True, False])
async def test_finalize_subprocess(async_client, setup_upload, tmp_path, db_session, valid):
    from app.config import get_settings
    from app.workers.attachments import run_one

    if not valid:
        setup_upload["sha256"] = sha(b"other")
    auth, url, key = await enqueue(async_client, setup_upload)
    assert await run_one(get_settings(), "test")
    result = (await async_client.get(url, headers=auth)).json()
    state = result["state"]
    assert result["failure_code"] == (None if valid else "INVALID_FILE")
    assert state == ("uploaded" if valid else "failed")
    rows = (await db_session.scalars(select(AttachmentJob).where(AttachmentJob.attachment_id == key))).all()
    statuses = {row.kind: row.status for row in rows}
    if valid:
        assert statuses == {"finalize": "succeeded", "parse": "queued"}
        assert (tmp_path / key / "original").read_bytes() == b"abcde"
        assert not list((tmp_path / key).glob("chunk-*"))
        assert await run_one(get_settings(), "parser")
        endpoint = "/api/attachments/" + key
        meta = (await async_client.get(endpoint, headers=auth)).json()
        assert (meta["parse_status"], meta["result_version"]) == ("ready", 1)
        preview = (await async_client.get(endpoint + "/preview", headers=auth)).json()
        assert preview["segments"][0]["text"] == "abcde"
        outsider = await login(async_client)
        assert (await async_client.get(endpoint + "/preview", headers=outsider)).status_code == 404
    else:
        assert statuses == {"finalize": "failed"}
        assert not (tmp_path / key / "original").exists()
    assert not list(tmp_path.rglob("*.staging"))


@pytest.mark.asyncio
async def test_finalize_reclaim_and_cancel_fence(async_client, setup_upload, db_session):
    from app.config import get_settings
    from app.services.attachments import jobs, uploads

    auth, url, _ = await enqueue(async_client, setup_upload)
    first, other = await asyncio.gather(jobs.claim("one"), jobs.claim("two"))
    assert (first is None) != (other is None)
    first = first or other
    assert await jobs.heartbeat(first)
    await db_session.execute(update(AttachmentJob).where(AttachmentJob.id == first.job_id).values(lease_until=0))
    await db_session.commit()
    second = await jobs.claim("replacement")
    assert second.token != first.token
    store = uploads.storage(get_settings())
    assert not await jobs.heartbeat(first)
    assert not await jobs.finish(first, store)
    assert (await async_client.delete(url, headers=auth)).status_code == 204
    assert not await jobs.finish(second, store)
    assert not (store.root / first.attachment_id / "original").exists()


@pytest.mark.asyncio
async def test_recover_after_file_publish_before_commit(async_client, setup_upload, db_session):
    from app.config import get_settings
    from app.services.attachments import jobs, uploads
    from app.workers.attachments import run_one

    auth, url, key = await enqueue(async_client, setup_upload)
    work = await jobs.claim("interrupted")
    settings = get_settings()
    store = uploads.storage(settings)
    store.prepare_original(key, work.token, work.chunk_count, work.size, work.sha256)
    store.publish_original(key, work.token)
    await db_session.execute(update(AttachmentJob).where(AttachmentJob.id == work.job_id).values(lease_until=0))
    await db_session.commit()
    assert await run_one(settings, "replacement")
    assert (await async_client.get(url, headers=auth)).json()["state"] == "uploaded"
    assert not await jobs.finish(work, store)
    assert await run_one(settings, "parser")


@pytest.mark.asyncio
async def test_transient_failure_retry_budget(async_client, setup_upload):
    from app.config import get_settings
    from app.services.attachments import jobs, uploads

    auth, url, _ = await enqueue(async_client, setup_upload)
    store = uploads.storage(get_settings())
    for _ in range(jobs.MAX_ATTEMPTS):
        work = await jobs.claim("test")
        assert work
        await jobs.finish(work, store, "WORKER_FAILURE")
    result = (await async_client.get(url, headers=auth)).json()
    assert result["state"] == "failed"
    assert result["failure_code"] == "WORKER_FAILURE"
    assert await jobs.claim("test") is None


def slow_finalize(*args):
    import time
    time.sleep(60)


@pytest.mark.asyncio
async def test_parse_failure_keeps_verified_upload(async_client, setup_upload, tmp_path):
    from app.config import get_settings
    from app.workers.attachments import run_one

    setup_upload["filename"] = "fake.pdf"
    auth, _, key = await enqueue(async_client, setup_upload)
    settings = get_settings()
    assert await run_one(settings, "finalize")
    assert await run_one(settings, "parse")
    endpoint = "/api/attachments/" + key
    meta = (await async_client.get(endpoint, headers=auth)).json()
    assert (meta["upload_status"], meta["parse_status"]) == ("uploaded", "failed")
    assert "格式" in meta["failure_reason"]
    assert (tmp_path / key / "original").read_bytes() == b"abcde"
    assert (await async_client.get(endpoint + "/preview", headers=auth)).status_code == 409


@pytest.mark.asyncio
async def test_timeout_reaps_child_and_requeues(async_client, setup_upload, monkeypatch, db_session):
    import multiprocessing
    from app.config import get_settings
    from app.workers import attachments

    auth, url, key = await enqueue(async_client, setup_upload)
    settings = get_settings()
    settings.attachment_limits.parse_timeout_seconds = 1
    monkeypatch.setattr(attachments, "finalize", slow_finalize)
    before = {p.pid for p in multiprocessing.active_children()}
    assert await attachments.run_one(settings, "timeout")
    assert {p.pid for p in multiprocessing.active_children()} <= before
    job = await db_session.scalar(select(AttachmentJob).where(AttachmentJob.attachment_id == key))
    assert (job.status, job.attempt, job.error) == ("queued", 1, "TASK_TIMEOUT")
    # Other tests share the fixture database; close this pending upload.
    assert (await async_client.delete(url, headers=auth)).status_code == 204

@pytest.mark.asyncio
async def test_disk_full_during_chunk_flush_is_retryable(async_client, setup_upload, tmp_path, monkeypatch):
    import errno
    import os

    auth = await login(async_client)
    init = await async_client.post(API, headers=auth, json=setup_upload)
    url = f"{API}/{init.json()['upload_id']}"
    headers = {**auth, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha(b"abc")}

    def full(_):
        raise OSError(errno.ENOSPC, "disk full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", full)
        response = await async_client.put(url + "/chunks/0", content=b"abc", headers=headers)
    assert response.status_code == 503 and response.json()["retryable"]
    assert str(tmp_path) not in response.text
    assert not list(tmp_path.rglob("*.staging"))
    assert (await async_client.get(url, headers=auth)).json()["confirmed_bytes"] == 0
    retry = await async_client.put(url + "/chunks/0", content=b"abc", headers=headers)
    assert retry.status_code == 200 and retry.json()["confirmed_bytes"] == 3

@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 4194303, 4194304, 4194305, 104857599, 104857600, 104857601])
async def test_init_actual_document_boundary(async_client, tmp_path, monkeypatch, size):
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", "true")
    monkeypatch.setenv("ATTACHMENT_STORAGE_ROOT", str(tmp_path))
    auth = await login(async_client)
    result = await async_client.post(API, headers=auth, json=dict(client_upload_id="boundary",
        filename="../../probe.txt", size_bytes=size, sha256="0"*64))
    if size > 104857600:
        assert result.status_code == 413
        return
    assert result.status_code == 201
    body = result.json()
    assert body["chunk_count"] == (size + 4194303) // 4194304
    assert (await async_client.delete(API + "/" + body["upload_id"], headers=auth)).status_code == 204

@pytest.mark.asyncio
async def test_canceled_running_job_stops_by_next_heartbeat(async_client, setup_upload, monkeypatch):
    import multiprocessing
    import time
    from app.config import get_settings
    from app.workers import attachments

    auth, url, _ = await enqueue(async_client, setup_upload)
    monkeypatch.setattr(attachments, "finalize", slow_finalize)
    prior = {p.pid for p in multiprocessing.active_children()}
    running = asyncio.create_task(attachments.run_one(get_settings(), "cancel-check"))
    async with asyncio.timeout(8):
        while not {p.pid for p in multiprocessing.active_children()} - prior:
            await asyncio.sleep(.05)
    started = time.monotonic()
    assert (await async_client.delete(url, headers=auth)).status_code == 204
    assert await asyncio.wait_for(running, attachments.jobs.LEASE_SECONDS / 3 + 1)
    assert time.monotonic() - started < attachments.jobs.LEASE_SECONDS / 3 + .5
    assert {p.pid for p in multiprocessing.active_children()} <= prior
    assert (await async_client.get(url, headers=auth)).json()["state"] == "canceled"

@pytest.mark.asyncio
async def test_cancel_while_chunk_body_is_in_flight(async_client, setup_upload, tmp_path):
    auth = await login(async_client)
    init = await async_client.post(API, headers=auth, json=setup_upload)
    url = API + "/" + init.json()["upload_id"]
    started, release = asyncio.Event(), asyncio.Event()

    async def blocks():
        yield b"a"
        started.set()
        await release.wait()
        yield b"bc"

    delivery = asyncio.create_task(async_client.put(url + "/chunks/0", content=blocks(), headers={
        **auth, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha(b"abc")}))
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert (await async_client.delete(url, headers=auth)).status_code == 204
    finally:
        release.set()
    assert (await delivery).status_code == 409
    status = (await async_client.get(url, headers=auth)).json()
    assert status["state"] == "canceled" and status["confirmed_bytes"] == 0
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]

@pytest.mark.asyncio
async def test_owned_download_retry_and_delete(async_client, setup_upload, tmp_path, db_session):
    from app.config import get_settings
    from app.models.attachment import Attachment, ChatMessageAttachment
    from app.workers.attachments import run_one

    owner, _, key = await enqueue(async_client, setup_upload)
    outsider = await login(async_client)
    endpoint = "/api/attachments/" + key
    for method, suffix in [("get", "/download"), ("post", "/retry"), ("delete", "")]:
        assert (await getattr(async_client, method)(endpoint + suffix, headers=outsider)).status_code == 404
    assert await run_one(get_settings(), "verify")
    assert (await async_client.delete(endpoint, headers=owner)).status_code == 409
    assert await run_one(get_settings(), "parse")
    original = await async_client.get(endpoint + "/download", headers=owner)
    assert original.content == b"abcde" and "attachment" in original.headers["content-disposition"]
    await db_session.execute(update(Attachment).where(Attachment.id == key).values(parse_status="failed"))
    await db_session.commit()
    responses = await asyncio.gather(*(async_client.post(endpoint+"/retry", headers=owner) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [202, 409]
    assert await run_one(get_settings(), "retry")
    assert (await async_client.get(endpoint, headers=owner)).json()["result_version"] == 2
    link = ChatMessageAttachment(message_id="test-message", attachment_id=key, result_version=2, ordinal=0, snapshot={})
    db_session.add(link)
    await db_session.commit()
    assert (await async_client.delete(endpoint, headers=owner)).status_code == 409
    await db_session.delete(link)
    await db_session.commit()
    assert (await async_client.delete(endpoint, headers=owner)).status_code == 204
    assert (await async_client.get(endpoint+"/download", headers=owner)).status_code == 404
    assert not (tmp_path/key/"original").exists()

@pytest.mark.asyncio
async def test_delete_chat_preserves_other_reference_and_original(async_client, setup_upload, tmp_path, db_session):
    from app.config import get_settings
    from app.models.chat import ChatSession, ChatMessage, AgentType
    from app.models.attachment import Attachment, ChatMessageAttachment, AttachmentChatRequest
    from app.workers.attachments import run_one

    auth, _, key = await enqueue(async_client, setup_upload)
    assert await run_one(get_settings(), "verify")
    assert await run_one(get_settings(), "parse")
    uid = (await db_session.get(Attachment, key)).user_id
    ids = []
    for _ in range(2):
        session = ChatSession(user_id=uid, agent_type=AgentType.RESUME)
        db_session.add(session)
        await db_session.flush()
        message = ChatMessage(session_id=session.id, role="user", content="example")
        db_session.add(message)
        await db_session.flush()
        db_session.add(ChatMessageAttachment(message_id=message.id, attachment_id=key, result_version=1,
            ordinal=0, snapshot={"attachment_id": key, "result_version": 1}))
        ids.append(session.id)
    pending = AttachmentChatRequest(user_id=uid, client_request_id="pending", request_hash="0"*64,
        message_id=message.id, generation_status="running", context_usage={})
    db_session.add(pending)
    await db_session.commit()
    endpoint = "/api/chat/sessions/"
    other = await login(async_client)
    assert (await async_client.delete(endpoint+ids[0], headers=other)).status_code == 404
    assert (await async_client.delete(endpoint+ids[1], headers=auth)).status_code == 409
    assert (await async_client.delete(endpoint+ids[0], headers=auth)).status_code == 204
    assert (await async_client.get(endpoint+ids[0]+"/messages", headers=auth)).status_code == 404
    history = await async_client.get(endpoint+ids[1]+"/messages", headers=auth)
    assert history.json()[0]["attachments"][0]["attachment_id"] == key
    file_url = "/api/attachments/"+key
    assert (await async_client.delete(file_url, headers=auth)).status_code == 409
    pending.generation_status = "succeeded"
    await db_session.commit()
    assert (await async_client.delete(endpoint+ids[1], headers=auth)).status_code == 204
    assert (await async_client.get(file_url+"/download", headers=auth)).content == b"abcde"
    assert (await async_client.delete(file_url, headers=auth)).status_code == 204
