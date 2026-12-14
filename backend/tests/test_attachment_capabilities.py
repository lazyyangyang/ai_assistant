import uuid

import pytest
from pydantic import ValidationError

from app.config import AttachmentLimits


@pytest.mark.asyncio
async def test_capabilities_require_identity(async_client):
    assert (await async_client.get("/api/attachments/capabilities")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_capabilities_reflect_available_pipeline(async_client, monkeypatch, enabled):
    name = uuid.uuid4().hex
    credentials = {"email": f"{name}@example.com", "password": "attachment-test"}
    assert (await async_client.post("/api/auth/register", json={"username": name, **credentials})).status_code == 201
    login = await async_client.post("/api/auth/login", json=credentials)
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", str(enabled))
    monkeypatch.setenv("ATTACHMENT_LIMITS", '{"document_bytes":1024}')
    response = await async_client.get("/api/attachments/capabilities", headers={
        "Authorization": f"Bearer {login.json()['access_token']}",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["limits"]["document_bytes"] == 1024
    assert body["limits"]["chunk_bytes"] == 4 * 1024 * 1024
    assert body["enabled"] is False
    assert body["context_modes"] == []
    assert body["parse_modes"] == (["text"] if enabled else [])
    formats = {item["extension"]: item for item in body["formats"]}
    assert set(formats) == {"txt", "md", "pdf", "docx", "doc", "png", "jpg", "jpeg", "webp"}
    assert all(not item["enabled"] and item["reason"] for item in formats.values())
    assert formats["txt"]["reason"] == ("当前模型的附件上下文容量尚未核验" if enabled else "聊天附件功能已关闭")


@pytest.mark.asyncio
async def test_configured_endpoint_advertises_text_formats():
    from app.config import Settings
    from app.routers.attachments import capabilities
    settings = Settings(_env_file=None, chat_attachments_enabled=True, attachment_context_tokens=9000,
        openai_model="test", attachment_verified_model="test", openai_base_url="http://example.invalid",
        attachment_verified_base_url="http://example.invalid/")
    result = await capabilities(settings)
    assert result.enabled and result.context_modes == ["full_text"]
    assert {f.extension for f in result.formats if f.enabled} == {"txt","md","docx","pdf"}


def test_chunk_size_must_be_positive():
    with pytest.raises(ValidationError):
        AttachmentLimits(chunk_bytes=0)
