import hashlib
import json
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.config import InterviewRetrievalConfig, Settings
from app.database import async_session_factory
from app.interview_contracts import InterviewPreparationRequest, project_capabilities
from app.models.chat_run import ChatRun
from app.models.chat import ChatSession


def preparation(**changes):
    return dict(client_request_id="request", resume_id="resume", resume_version=1,
                materials=[{"attachment_id": "a", "result_version": 1}], **changes)


def test_preparation_contract():
    request = InterviewPreparationRequest(**preparation())
    assert request.jd_context is None
    assert request.mode == "project"
    assert request.materials[0].accepted_partial_version is None


@pytest.mark.parametrize("change", [
    {"resume_id": ""}, {"resume_version": 0}, {"materials": []},
    {"materials": [{"attachment_id": "a", "result_version": 1}] * 2},
    {"materials": [{"attachment_id": "a", "result_version": 2, "accepted_partial_version": 1}]},
    {"resume_content": "client cannot supply trusted resume snapshot"},
    {"user_id": "other"},
])
def test_invalid_preparation(change):
    with pytest.raises(ValidationError):
        InterviewPreparationRequest(**(preparation() | change))


@pytest.mark.parametrize("change", [{"top_k": 0}, {"max_attempts": 0}, {"max_attempts": 100},
                                     {"timeout_seconds": 0}, {"embedding_dimensions": -1}])
def test_configuration_is_bounded(change):
    with pytest.raises(ValidationError):
        InterviewRetrievalConfig(**change)


def test_configuration_cannot_bypass_missing_pipeline():
    for enabled in (False, True):
        caps = project_capabilities(Settings(_env_file=None, interview_project_enabled=enabled))
        assert not caps.enabled
        assert caps.code == ("INTERVIEW_DEPENDENCY_UNAVAILABLE" if enabled else "INTERVIEW_PROJECT_DISABLED")


async def login(client):
    name = uuid.uuid4().hex
    credentials = {"email": f"{name}@example.com", "password": "password123"}
    user = (await client.post("/api/auth/register", json={"username": name, **credentials})).json()
    token = (await client.post("/api/auth/login", json=credentials)).json()["access_token"]
    return user["id"], {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_authenticated_capabilities(async_client, monkeypatch):
    assert (await async_client.get("/api/interviews/capabilities")).status_code == 401
    _, headers = await login(async_client)
    for enabled, code in [(False, "INTERVIEW_PROJECT_DISABLED"), (True, "INTERVIEW_DEPENDENCY_UNAVAILABLE")]:
        monkeypatch.setenv("INTERVIEW_PROJECT_ENABLED", str(enabled))
        response = await async_client.get("/api/interviews/capabilities", headers=headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["code"] == code
        assert response.json()["enabled"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_no_silent_fallback_or_persistent_side_effects(async_client, monkeypatch, enabled):
    monkeypatch.setenv("INTERVIEW_PROJECT_ENABLED", str(enabled))
    monkeypatch.setenv("CHAT_RUNS_ENABLED", "true")
    uid, headers = await login(async_client)
    for path, content in [("/api/chat/runs", {"client_request_id": "r", "content": "开始"}),
                          ("/api/chat/stream", {"messages": [{"role": "user", "content": "开始"}]})]:
        base = {"agent_type": "interview", **content}
        response = await async_client.post(path, headers=headers, json={**base, "interview_mode": "project"})
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == ("INTERVIEW_DEPENDENCY_UNAVAILABLE" if enabled else "INTERVIEW_PROJECT_DISABLED")
        for fields in [{"interview_snapshot_id": "foreign"}, {"retry_of_run_id": "foreign"},
                       {"retrieval_fallback": "ordinary_once"},
                       {"agent_type": "resume", "interview_mode": "project"}]:
            response = await async_client.post(path, headers=headers, json={**base, **fields})
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "INTERVIEW_MODE_CONFLICT"
    async with async_session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(ChatRun).where(ChatRun.user_id == uid)) == 0
        assert await db.scalar(select(func.count()).select_from(ChatSession).where(ChatSession.user_id == uid)) == 0


@pytest.mark.asyncio
async def test_ordinary_hash_remains_compatible(async_client, monkeypatch):
    monkeypatch.setenv("CHAT_RUNS_ENABLED", "true")
    _, headers = await login(async_client)
    body = {"agent_type": "interview", "client_request_id": "ordinary", "content": "开始"}
    first = await async_client.post("/api/chat/runs", headers=headers, json=body)
    assert first.status_code == 200
    legacy_payload = {"agent_type": "interview", "session_id": None, "content": "开始", "mode": "new"}
    expected = hashlib.sha256(json.dumps(legacy_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    async with async_session_factory() as db:
        assert (await db.get(ChatRun, first.json()["id"])).request_hash == expected
    replay = await async_client.post("/api/chat/runs", headers=headers, json={**body, "interview_mode": "ordinary"})
    assert replay.json()["id"] == first.json()["id"]
    await async_client.post(f"/api/chat/runs/{first.json()['id']}/cancel", headers=headers)
