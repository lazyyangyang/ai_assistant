import pytest
from fastapi import Response
from app.config import Settings
from app.routers.interview import upload_capabilities


@pytest.mark.asyncio
async def test_upload_does_not_require_model_context_capacity():
    for project, attachments in ((False, False), (True, False), (False, True), (True, True)):
        settings = Settings(_env_file=None, interview_project_enabled=project,
            chat_attachments_enabled=attachments, attachment_context_tokens=0)
        response = Response()
        caps = await upload_capabilities(response, settings)
        assert caps.enabled == (project and attachments)
        assert {f.extension for f in caps.formats} == {'txt', 'md', 'pdf', 'docx'}
        assert all(f.enabled == caps.enabled for f in caps.formats)
        assert caps.context_modes == []
        assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.asyncio
async def test_upload_and_recovery_require_authentication(async_client):
    for path in ('/api/interviews/upload-capabilities', '/api/interviews/preparations/by-request/request'):
        assert (await async_client.get(path)).status_code == 401
