"""Versioned project-interview contracts; no provider calls or implicit fallback."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.config import Settings

InterviewMode = Literal["ordinary", "project"]
InterviewPhase = Literal["validating", "retrieving", "evidence_ready", "generating", "feedback"]
IndexState = Literal["queued", "building", "ready", "failed", "stale"]
EvidenceState = Literal["candidate", "prepared", "submitted", "cited"]


class InterviewSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    attachment_id: str = Field(min_length=1, max_length=128)
    result_version: int = Field(ge=1)
    accepted_partial_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_acceptance(self):
        if self.accepted_partial_version not in (None, self.result_version):
            raise ValueError("partial 确认必须属于当前解析版本")
        return self


class InterviewPreparationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: str = Field(min_length=1, max_length=128)
    mode: Literal["project"] = "project"
    resume_id: str = Field(min_length=1, max_length=128)
    resume_version: int = Field(ge=1)
    jd_context: dict[str, object] | None = None
    materials: list[InterviewSelection] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def unique_files(self):
        ids = [item.attachment_id for item in self.materials]
        if len(ids) != len(set(ids)):
            raise ValueError("同一文件只能选择一次")
        return self


class InterviewRunFields(BaseModel):
    interview_mode: InterviewMode = "ordinary"
    interview_snapshot_id: str | None = Field(default=None, min_length=1, max_length=128)
    retry_of_run_id: str | None = Field(default=None, min_length=1, max_length=128)
    retrieval_fallback: Literal["none", "ordinary_once"] = "none"


class InterviewCapabilities(BaseModel):
    preparation_enabled: bool = False
    schema_version: Literal["interview-v1"] = "interview-v1"
    enabled: bool = False
    code: Literal["INTERVIEW_PROJECT_DISABLED", "INTERVIEW_DEPENDENCY_UNAVAILABLE", "INTERVIEW_READY"]
    reason: str
    formats: list[str] = Field(default_factory=lambda: ["txt", "md", "pdf", "docx"])


def project_capabilities(settings: Settings) -> InterviewCapabilities:
    if not settings.interview_project_enabled:
        return InterviewCapabilities(code="INTERVIEW_PROJECT_DISABLED", reason="项目资料面试尚未启用")
    cfg = settings.interview_retrieval
    if (settings.interview_runs_enabled and settings.interview_index_enabled and settings.chat_runs_enabled
            and settings.embedding_provider_ready
            and cfg.model and cfg.embedding_model and cfg.embedding_dimensions > 0 and cfg.context_tokens > cfg.output_tokens):
        return InterviewCapabilities(preparation_enabled=True, enabled=True, code='INTERVIEW_READY',
                                     reason='资料面试任务已启用；开始前仍需校验本会话资料')
    return InterviewCapabilities(preparation_enabled=True, code="INTERVIEW_DEPENDENCY_UNAVAILABLE",
                                 reason="可确认资料快照；资料任务尚未开放或依赖配置不完整")


def guard_interview_request(request: InterviewRunFields, settings: Settings) -> None:
    project_fields = (request.interview_snapshot_id or request.retry_of_run_id
                      or request.retrieval_fallback != "none")
    if request.interview_mode == "ordinary":
        if project_fields:
            raise HTTPException(422, {"code": "INTERVIEW_MODE_CONFLICT", "message": "资料快照、重试和降级字段仅用于资料面试"})
        return
    if getattr(request, "agent_type", None) != "interview":
        raise HTTPException(422, {"code": "INTERVIEW_MODE_CONFLICT", "message": "资料模式仅用于模拟面试"})
    capability = project_capabilities(settings)
    if capability.enabled:
        raise HTTPException(422, {'code': 'INTERVIEW_MODE_CONFLICT', 'message': '请使用资料面试专属任务入口'})
    raise HTTPException(503, {"code": capability.code, "message": capability.reason})
