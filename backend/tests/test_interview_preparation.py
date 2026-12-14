import asyncio
import hashlib
import uuid

import pytest
from sqlalchemy import select

from app.database import async_session_factory
from app.models.attachment import Attachment, AttachmentUpload
from app.models.resume import Resume
from app.models.interview import InterviewSnapshot, InterviewMaterial
from app.models.chat import ChatSession


async def account(client):
    name = uuid.uuid4().hex
    credentials = {"email": f"{name}@example.com", "password": "password123"}
    uid = (await client.post('/api/auth/register', json={**credentials, 'username': name})).json()['id']
    token = (await client.post('/api/auth/login', json=credentials)).json()['access_token']
    return uid, {'Authorization': 'Bearer ' + token}


async def fixtures(client):
    uid, headers = await account(client)
    async with async_session_factory() as db:
        r = Resume(user_id=uid, title='R1', version=1, content='简历' * 5000 + 'TAIL')
        a = Attachment(user_id=uid, filename='project.md', size_bytes=10, sha256='a'*64,
            upload_status='uploaded', parse_status='ready', result_version=1, warnings=[], coverage={})
        db.add_all([r, a]); await db.flush()
        db.add(AttachmentUpload(attachment_id=a.id, user_id=uid, client_upload_id=uuid.uuid4().hex,
            chunk_size=10, chunk_count=1, expires_at=1, reserved_bytes=0, state='uploaded', version=1))
        await db.commit()
        return uid, headers, dict(client_request_id=uuid.uuid4().hex, resume_id=r.id, resume_version=1,
            materials=[{'attachment_id': a.id, 'result_version': 1}])


@pytest.mark.asyncio
async def test_snapshot_atomic_replay_history_and_isolation(async_client, monkeypatch):
    monkeypatch.setenv('INTERVIEW_PROJECT_ENABLED', 'true')
    monkeypatch.setenv('CHAT_RUNS_ENABLED', 'true')
    uid, headers, body = await fixtures(async_client)
    first, replay = await asyncio.gather(*[async_client.post('/api/interviews/preparations', headers=headers, json=body) for _ in range(2)])
    assert first.status_code == replay.status_code == 200
    data = first.json()
    lookup = await async_client.get('/api/interviews/preparations/by-request/' + body['client_request_id'], headers=headers)
    assert lookup.json()['id'] == data['id']
    assert lookup.headers['Cache-Control'] == 'no-store'
    assert data['id'] == replay.json()['id'] and not data['can_start']
    assert data['state'] == 'awaiting_index' and data['payload']['jd_context'] is None
    original = data['payload']['resume']['content']
    assert len(original) > 8000 and original.endswith('TAIL')
    assert data['payload']['resume']['sha256'] == hashlib.sha256(original.encode()).hexdigest()
    assert (await async_client.post('/api/interviews/preparations', headers=headers,
        json={**body, 'jd_context': {'summary': 'changed'}})).status_code == 409
    aid = body['materials'][0]['attachment_id']
    assert (await async_client.delete('/api/attachments/' + aid, headers=headers)).status_code == 409
    metadata = await async_client.get('/api/attachments/' + aid, headers=headers)
    assert 'delete' not in metadata.json()['allowed_actions']
    sid = data['session_id']
    assert (await async_client.get(f'/api/attachments/{aid}/sessions', headers=headers)).json()[0]['id'] == sid
    assert (await async_client.post('/api/chat/runs', headers=headers, json={
        'agent_type': 'interview', 'session_id': sid, 'content': 'bypass', 'client_request_id': 'bypass'})).status_code == 409
    assert (await async_client.post('/api/chat/stream', headers=headers, json={
        'agent_type': 'interview', 'session_id': sid, 'messages': [{'role': 'user', 'content': 'bypass'}]})).status_code == 409
    _, other_headers = await account(async_client)
    assert (await async_client.get('/api/interviews/preparations/by-request/' + body['client_request_id'], headers=other_headers)).json() is None
    assert (await async_client.get(f'/api/attachments/{aid}/sessions', headers=other_headers)).status_code == 404
    assert (await async_client.get(f'/api/interviews/{sid}/snapshot', headers=other_headers)).status_code == 404
    assert (await async_client.post('/api/interviews/preparations', headers=other_headers, json=body)).status_code == 404
    assert (await async_client.get('/api/interviews/materials', headers=other_headers)).json()['items'] == []
    async with async_session_factory() as db:
        (await db.get(Resume, body['resume_id'])).content = 'new content'
        (await db.get(Attachment, aid)).result_version = 2
        await db.commit()
    monkeypatch.setenv('INTERVIEW_PROJECT_ENABLED', 'false')
    historical = (await async_client.get(f'/api/interviews/{sid}/snapshot', headers=headers)).json()
    assert historical['payload'] == data['payload']
    assert historical['invalid_material_ids'] == [aid]
    assert historical['state'] == 'invalidated'
    assert (await async_client.delete(f'/api/chat/sessions/{sid}', headers=headers)).status_code == 204
    async with async_session_factory() as db:
        assert await db.get(InterviewSnapshot, data['id']) is None
        assert await db.scalar(select(InterviewMaterial).where(InterviewMaterial.attachment_id == aid)) is None
        assert await db.get(Attachment, aid) is not None
        assert await db.get(ChatSession, sid) is None


@pytest.mark.asyncio
async def test_retention_clock_starts_only_when_last_snapshot_is_deleted(async_client, monkeypatch):
    from datetime import datetime
    monkeypatch.setenv('INTERVIEW_PROJECT_ENABLED', 'true')
    _, headers, body = await fixtures(async_client)
    first = (await async_client.post('/api/interviews/preparations', headers=headers, json=body)).json()
    second = (await async_client.post('/api/interviews/preparations', headers=headers,
        json={**body, 'client_request_id': uuid.uuid4().hex})).json()
    aid = body['materials'][0]['attachment_id']
    async with async_session_factory() as db:
        (await db.get(Attachment, aid)).updated_at = datetime(2000, 1, 1)
        await db.commit()
    assert (await async_client.delete('/api/chat/sessions/' + first['session_id'], headers=headers)).status_code == 204
    async with async_session_factory() as db:
        assert (await db.get(Attachment, aid)).updated_at.year == 2000
    assert (await async_client.delete('/api/attachments/' + aid, headers=headers)).status_code == 409
    assert (await async_client.delete('/api/chat/sessions/' + second['session_id'], headers=headers)).status_code == 204
    async with async_session_factory() as db:
        assert (await db.get(Attachment, aid)).updated_at.year > 2000


@pytest.mark.asyncio
async def test_preparation_validates_partial_version_format_and_rolls_back(async_client, monkeypatch):
    monkeypatch.setenv('INTERVIEW_PROJECT_ENABLED', 'true')
    uid, headers, body = await fixtures(async_client)
    aid = body['materials'][0]['attachment_id']
    for field, value, code in [('result_version', 2, 'INTERVIEW_VERSION_CONFLICT'),
        ('parse_status', 'processing', 'INTERVIEW_NOT_READY'), ('filename', 'legacy.doc', 'INTERVIEW_NOT_READY'),
        ('parse_status', 'partial', 'INTERVIEW_PARTIAL_NOT_ACCEPTED')]:
        async with async_session_factory() as db:
            a = await db.get(Attachment, aid)
            a.result_version = 1; a.parse_status = 'ready'; a.filename = 'project.md'
            setattr(a, field, value); await db.commit()
        result = await async_client.post('/api/interviews/preparations', headers=headers, json=body)
        assert result.status_code == 409, result.text
        assert result.json()['detail']['code'] == code
        async with async_session_factory() as db:
            assert await db.scalar(select(InterviewSnapshot).where(InterviewSnapshot.user_id == uid)) is None
            assert await db.scalar(select(ChatSession).where(ChatSession.user_id == uid)) is None
    body['materials'][0]['accepted_partial_version'] = 1
    accepted = await async_client.post('/api/interviews/preparations', headers=headers, json=body)
    assert accepted.status_code == 200
    assert accepted.json()['payload']['materials'][0]['accepted_partial_at']


def test_migration_preserves_history_and_refuses_destructive_downgrade(tmp_path, monkeypatch):
    import sqlite3
    from alembic import command
    from alembic.config import Config
    path = tmp_path / 'interview-migration.db'
    monkeypatch.setenv('DATABASE_URL', f'sqlite+aiosqlite:///{path.as_posix()}')
    config = Config('alembic.ini')
    command.upgrade(config, 'a015_upload_media_type')
    command.upgrade(config, 'head')
    command.downgrade(config, 'a015_upload_media_type')
    command.upgrade(config, 'head')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users(id,username,email,hashed_password) VALUES ('u','u','u@example.com','x')")
        db.execute("INSERT INTO chat_sessions(id,user_id,agent_type,title,status) VALUES ('s','u','INTERVIEW','s','ACTIVE')")
        db.execute("INSERT INTO interview_snapshots(id,user_id,session_id,client_request_id,request_hash,payload) VALUES ('i','u','s','r','hash','{}')")
    with pytest.raises(RuntimeError, match='Refusing'):
        command.downgrade(config, 'a015_upload_media_type')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT id FROM interview_snapshots').fetchone() == ('i',)
