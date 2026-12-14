"""Request/response schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from app.models.chat import AgentType, SessionStatus
from app.config import AttachmentLimits
from app.interview_contracts import InterviewRunFields


UploadStatus = Literal["uploading", "verifying", "uploaded", "failed", "canceled", "expired"]
ParseStatus = Literal["pending", "queued", "processing", "ready", "partial", "needs_ocr", "failed", "unsupported"]


class AttachmentFormat(BaseModel):
    extension: str
    enabled: bool
    reason: str | None = None


class AttachmentCapabilities(BaseModel):
    enabled: bool
    formats: list[AttachmentFormat]
    limits: AttachmentLimits
    parse_modes: list[str]
    context_modes: list[str]


class AttachmentInfo(BaseModel):
    coverage: dict[str, int] = Field(default_factory=dict)
    id: str
    filename: str
    size_bytes: int = Field(ge=0)
    upload_status: UploadStatus
    parse_status: ParseStatus
    result_version: int = Field(ge=0)
    pages: int | None = Field(default=None, ge=0)
    warnings: list[str] = Field(default_factory=list)
    failure_reason: str | None = None
    allowed_actions: list[str] = Field(default_factory=list)


class UploadInit(BaseModel):
    client_upload_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0, strict=True)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    declared_media_type: str = Field(default="application/octet-stream", max_length=128)


class UploadInfo(BaseModel):
    failure_code: str | None = None
    upload_id: str
    attachment_id: str
    filename: str
    size_bytes: int
    sha256: str
    chunk_size: int
    chunk_count: int
    expires_at: int
    state: UploadStatus
    confirmed_indices: list[int]
    confirmed_bytes: int


class AttachmentError(BaseModel):
    code: Literal["SIZE_EXCEEDED", "UNSUPPORTED_FORMAT", "INVALID_FILE", "HASH_MISMATCH",
                  "STATE_CONFLICT", "UPLOAD_EXPIRED", "RATE_LIMITED", "RESOURCE_UNAVAILABLE",
                  "NOT_FOUND", "CONTEXT_BUDGET_EXCEEDED"]
    message: str
    retryable: bool
    details: dict = Field(default_factory=dict)
    request_id: str


# ── Auth ──────────────────────────────────────────────

class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    session_id: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    id: str
    username: str
    email: str

    model_config = {"from_attributes": True}


# ── Chat ──────────────────────────────────────────────

class ChatMessageIn(BaseModel):
    role: str = Field(pattern=r"^(user|assistant)$")
    content: str


class AttachmentTurn(BaseModel):
    history_attachment_message_id: str | None = None
    attachment_ids: list[str] = Field(default_factory=list)
    attachment_versions: dict[str, int] = Field(default_factory=dict)
    accepted_partial_versions: dict[str, int] = Field(default_factory=dict)
    context_mode: Literal["full_text"] = "full_text"


class ChatRequest(AttachmentTurn, InterviewRunFields):
    client_request_id: str | None = Field(default=None, min_length=1, max_length=128)
    agent_type: str = Field(pattern=r"^(jd|resume|interview)$")
    messages: list[ChatMessageIn]
    session_id: str | None = None
    resume_id: str | None = None
    jd_context: dict[str, object] | None = None


class ChatSessionOut(BaseModel):
    id: str
    agent_type: AgentType
    title: str
    status: SessionStatus
    resume_id: str | None = None
    jd_content: str | None = None
    feedback: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ChatMessageOut(BaseModel):
    attachments: list[dict] = Field(default_factory=list)
    context_usage: dict | None = None
    generation_status: str | None = None
    id: str
    session_id: str
    role: str
    content: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ── Resume ────────────────────────────────────────────

class ResumeOut(BaseModel):
    id: str
    version: int
    title: str
    content: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ResumeUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=128)
    is_active: bool | None = None


class ResumeCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1)
    is_active: bool = True


# ── STT ──────────────────────────────────────────────
class TranscribeResponse(BaseModel):
    text: str


# ── TTS ──────────────────────────────────────────────
class TtsSynthesizeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    # Optional overrides so different providers can tune voice/model.
    voice: str | None = None
    model: str | None = None
