import json
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.models.attachment import Attachment, AttachmentSegment
from app.models.chat import ChatSession
from app.models.chat_run import ChatRun


@pytest.mark.asyncio
@pytest.mark.parametrize("agent,use_tasks", [("resume", False), ("interview", False), ("jd", True), ("resume", True), ("interview", True)])
async def test_attachment_turn(async_client, db_session, monkeypatch, agent, use_tasks):
    name = uuid.uuid4().hex
    credentials = {"email":name+"@example.com", "password":"password123"}
    user = (await async_client.post("/api/auth/register", json={**credentials,"username":name})).json()
    token = (await async_client.post("/api/auth/login", json=credentials)).json()["access_token"]
    headers = {"Authorization": "Bearer "+token}
    for k,v in {"CHAT_ATTACHMENTS_ENABLED":"true","CHAT_RUNS_ENABLED":"true",
                "OPENAI_MODEL":"sample","ATTACHMENT_VERIFIED_MODEL":"sample",
                "OPENAI_BASE_URL":"http://invalid.local","ATTACHMENT_VERIFIED_BASE_URL":"http://invalid.local",
                "ATTACHMENT_CONTEXT_TOKENS":"100000"}.items():
        monkeypatch.setenv(k,v)
    record = Attachment(user_id=user["id"], filename="sample.txt", size_bytes=3, sha256="0"*64,
        upload_status="uploaded", parse_status="ready", result_version=1, warnings=[], coverage={"characters":3})
    db_session.add(record)
    await db_session.flush()
    db_session.add(AttachmentSegment(attachment_id=record.id, result_version=1, ordinal=0, text="END",
                                     token_estimate=3,warnings=[]))
    await db_session.commit()
    body = dict(attachment_ids=[record.id], attachment_versions={record.id:1}, client_request_id=name)
    url = "/api/chat/runs" if use_tasks else "/api/chat/stream"
    if use_tasks:
        body.update(agent_type=agent)
    if not use_tasks:
        body.update(agent_type=agent, messages=[])

    async def generate(plan):
        assert "END" in plan.messages[-2].content
        yield "answer"
    monkeypatch.setattr("app.routers.chat.stream_attachment_response", generate)
    bad = await async_client.post(url, headers=headers, json={**body, "attachment_versions":{record.id:2}})
    assert bad.status_code == 409
    assert not await db_session.scalar(select(func.count()).select_from(ChatSession).where(ChatSession.user_id==user["id"]))
    first = await async_client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    duplicate = await async_client.post(url, headers=headers, json=body)
    if use_tasks:
        run = first.json()
        assert duplicate.json()["id"] == run["id"]
        sid = run["session_id"]
        snapshot = json.loads((await db_session.get(ChatRun, run["id"])).input_json)
        if agent == "jd":
            assert "END" in snapshot["raw_jd"]
        assert snapshot["agent_type"] == agent
        from app import worker
        async def extract(raw, *, output_tokens):
            assert "END" in raw and output_tokens > 0
            return {"summary":"test"}
        monkeypatch.setattr(worker, "stream_attachment_response", generate)
        monkeypatch.setattr(worker, "extract_jd_structured", extract)
        claimed = await worker.claim("attachment-test")
        assert claimed.id == run["id"]
        await worker.execute(claimed, AsyncMock())
        assert claimed.status == "succeeded"
    else:
        sid = first.headers["X-Session-Id"]
        assert duplicate.status_code == 409 and duplicate.json()["detail"]["session_id"] == sid
        assert "event: attachment_context" in first.text and "event: done" in first.text
    messages = (await async_client.get(f"/api/chat/sessions/{sid}/messages", headers=headers)).json()
    assert len(messages) == 2
    assert messages[0]["content"] == "" and messages[0]["attachments"][0]["attachment_id"] == record.id
    assert messages[1]["attachments"] == []
    assert messages[0]["context_usage"]["mode"] == "full_text"
    if not use_tasks:
        again = await async_client.post(url, headers=headers, json={
            "agent_type":agent, "session_id":sid, "messages":[{"role":"user","content":"继续"}],
            "history_attachment_message_id":messages[0]["id"], "client_request_id":name+"-followup"})
        assert again.status_code == 200 and "event: done" in again.text

    if agent == "resume" and not use_tasks:
        from app.database import async_session_factory
        from app.routers.chat import attachment_stream
        from app.schemas import ChatRequest
        interrupted = {**body, "session_id": sid, "client_request_id": name + "-interrupt"}
        async with async_session_factory() as stream_db:
            response = await attachment_stream(ChatRequest(**interrupted), user["id"], stream_db)
            assert (await anext(response.body_iterator))["event"] == "attachment_context"
            await response.body_iterator.aclose()
        replay = await async_client.post(url, headers=headers, json=interrupted)
        assert replay.status_code == 409 and replay.json()["detail"]["generation_status"] == "failed"
    if agent == "interview" and not use_tasks:
        feedback = AsyncMock(return_value={"overallScore": 8, "overallSummary": "done", "aspects": [], "improvements": []})
        monkeypatch.setattr("app.routers.chat.extract_interview_feedback", feedback)
        end = await async_client.post(url, headers=headers, json={"agent_type":agent, "session_id":sid,
            "messages":[{"role":"user","content":"结束面试"}]})
        assert end.status_code == 200 and "event: done" in end.text
        assert feedback.await_count == 1 and any(m["content"] == "answer" for m in feedback.await_args.kwargs["history"])
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", "false")
    history = await async_client.get(f"/api/chat/sessions/{sid}/messages", headers=headers)
    assert history.status_code == 200 and history.json()[0]["attachments"][0]["attachment_id"] == record.id
    preview = await async_client.get(f"/api/attachments/{record.id}/preview", headers=headers)
    assert preview.status_code == 200 and preview.json()["segments"][0]["text"] == "END"
