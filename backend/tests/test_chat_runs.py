import uuid
import pytest
from app.config import get_settings


@pytest.mark.asyncio
async def test_run_admission(async_client, monkeypatch):
    monkeypatch.setenv('CHAT_RUNS_ENABLED', 'true')
    name = uuid.uuid4().hex
    credentials = {'email': f'{name}@example.com', 'password': 'password123'}
    await async_client.post('/api/auth/register', json={**credentials, 'username': name})
    login = await async_client.post('/api/auth/login', json=credentials)
    headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
    body = {'client_request_id': name, 'content': 'Python engineer'}
    first = await async_client.post('/api/chat/runs', json=body, headers=headers)
    assert first.status_code == 200, first.text
    run = first.json()
    duplicate = await async_client.post('/api/chat/runs', json=body, headers=headers)
    assert duplicate.json()['id'] == run['id']
    conflict = await async_client.post('/api/chat/runs', json={**body, 'content': 'changed'}, headers=headers)
    assert conflict.status_code == 409
    busy = await async_client.post('/api/chat/runs', json={**body, 'client_request_id': name + '2', 'session_id': run['session_id']}, headers=headers)
    assert busy.status_code == 409
    assert (await async_client.get('/api/chat/runs/' + run['id'])).status_code == 401
    cancelled = await async_client.post('/api/chat/runs/' + run['id'] + '/cancel', headers=headers)
    assert cancelled.json()['status'] == 'cancelled'
    assert (await async_client.post('/api/chat/runs/' + run['id'] + '/cancel', headers=headers)).json()['status'] == 'cancelled'



@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', ['true', 'false'])
async def test_jd_stream_is_retired(async_client, monkeypatch, enabled):
    monkeypatch.setenv('CHAT_RUNS_ENABLED', enabled)
    name = uuid.uuid4().hex
    credentials = {'email': f'{name}@example.com', 'password': 'password123'}
    await async_client.post('/api/auth/register', json={**credentials, 'username': name})
    login = await async_client.post('/api/auth/login', json=credentials)
    response = await async_client.post('/api/chat/stream',
        headers={'Authorization': 'Bearer ' + login.json()['access_token']},
        json={'agent_type': 'jd', 'messages': [{'role': 'user', 'content': 'Python engineer'}]})
    assert response.status_code == 410


@pytest.mark.asyncio
@pytest.mark.parametrize('agent_type', ['resume', 'interview'])
async def test_generic_run_admission_and_context(async_client, monkeypatch, agent_type):
    import json
    from app.database import async_session_factory
    from app.models.chat_run import ChatRun
    from app.models.resume import Resume
    monkeypatch.setenv('CHAT_RUNS_ENABLED', 'true')
    name = uuid.uuid4().hex
    credentials = {'email': f'{name}@example.com', 'password': 'password123'}
    user = (await async_client.post('/api/auth/register', json={**credentials, 'username': name})).json()
    token = (await async_client.post('/api/auth/login', json=credentials)).json()['access_token']
    headers = {'Authorization': 'Bearer ' + token}
    async with async_session_factory() as db:
        resume = Resume(user_id=user['id'], content='original resume')
        db.add(resume)
        await db.commit()
        resume_id = resume.id
    body = {'client_request_id': name, 'agent_type': agent_type, 'content': 'start',
            'resume_id': resume_id, 'jd_context': {'summary': 'target job'}}
    first = await async_client.post('/api/chat/runs', json=body, headers=headers)
    assert first.status_code == 200, first.text
    run = first.json()
    assert (await async_client.post('/api/chat/runs', json=body, headers=headers)).json()['id'] == run['id']
    async with async_session_factory() as db:
        context = json.loads((await db.get(ChatRun, run['id'])).input_json)
        (await db.get(Resume, resume_id)).content = 'edited later'
        await db.commit()
    assert context['resume_context'] == 'original resume'
    assert json.loads(context['jd_context']) == {'summary': 'target job'}
    assert context['agent_type'] == agent_type
    legacy = await async_client.post('/api/chat/stream', headers=headers, json={
        'agent_type': agent_type, 'session_id': run['session_id'], 'messages': [{'role': 'user', 'content': 'bypass'}]})
    assert legacy.status_code == 410
    await async_client.post('/api/chat/runs/' + run['id'] + '/cancel', headers=headers)
    wrong = await async_client.post('/api/chat/runs', headers=headers, json={**body,
        'client_request_id': name+'wrong', 'session_id': run['session_id'], 'agent_type': 'jd'})
    assert wrong.status_code == 404
    missing = await async_client.post('/api/chat/runs', headers=headers, json={**body,
        'client_request_id': name+'missing', 'resume_id': 'missing'})
    assert missing.status_code == 404
