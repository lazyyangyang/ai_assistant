from pydantic import BaseModel, Field, PositiveInt
from pydantic_settings import BaseSettings


class AttachmentLimits(BaseModel):
    document_bytes: PositiveInt = 104857600
    image_bytes: PositiveInt = 20971520
    image_pixels: PositiveInt = 25000000
    files_per_message: PositiveInt = 5
    message_bytes: PositiveInt = 209715200
    user_bytes: PositiveInt = 1073741824
    files_per_tab: PositiveInt = 2
    chunks_per_file: PositiveInt = 2
    active_uploads_per_user: PositiveInt = 4
    chunk_bytes: PositiveInt = 4194304
    pdf_pages: PositiveInt = 500
    text_characters: PositiveInt = 5000000
    docx_expanded_bytes: PositiveInt = 209715200
    docx_entries: PositiveInt = 10000
    docx_entry_bytes: PositiveInt = 104857600
    parse_timeout_seconds: PositiveInt = 120
    ocr_timeout_seconds: PositiveInt = 600
    worker_memory_bytes: PositiveInt = 536870912
    upload_ttl_seconds: PositiveInt = 86400
    unlinked_ttl_seconds: PositiveInt = 604800


class InterviewRetrievalConfig(BaseModel):
    version: str = Field(default="interview-v1", min_length=1)
    model: str = ""
    context_tokens: int = Field(default=0, ge=0)
    output_tokens: PositiveInt = 2048
    embedding_model: str = ""
    embedding_dimensions: int = Field(default=0, ge=0, le=4096)
    embedding_batch_size: int = Field(default=10, ge=1, le=64)
    index_max_chunks: int = Field(default=512, ge=1, le=2048)
    index_timeout_seconds: int = Field(default=600, ge=10, le=3600)
    embedding_input_bytes: int = Field(default=16000, ge=128, le=64000)
    chunk_characters: int = Field(default=1200, ge=128, le=16000)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: float = Field(default=0.0, ge=-1, le=1)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_attempts: int = Field(default=3, ge=1, le=5)


class Settings(BaseSettings):
    interview_index_enabled: bool = False
    interview_project_enabled: bool = False
    interview_runs_enabled: bool = False
    interview_reports_enabled: bool = False
    interview_retrieval: InterviewRetrievalConfig = Field(default_factory=InterviewRetrievalConfig)
    attachment_doc_image: str = Field(default="", pattern=r"^(?:sha256:[0-9a-f]{64})?$")
    attachment_verified_model: str = ""
    attachment_verified_base_url: str = ""
    attachment_context_tokens: int = Field(default=0, ge=0)
    attachment_output_tokens: PositiveInt = 2048
    attachment_storage_root: str = ".attachment-data"
    attachment_min_free_bytes: int = Field(default=256 * 1024 * 1024, ge=0)
    chat_attachments_enabled: bool = False
    attachment_limits: AttachmentLimits = Field(default_factory=AttachmentLimits)
    chat_runs_enabled: bool = False
    chat_runs_per_user: int = Field(default=3, ge=1)
    chat_runs_capacity: int = Field(default=100, ge=1)
    redis_url: str = 'redis://127.0.0.1:6379/0'
    run_environment: str = 'development'
    run_worker_concurrency: int = Field(default=2, ge=1, le=16)
    run_lease_seconds: int = Field(default=60, ge=30)
    run_snapshot_seconds: float = Field(default=2, ge=1, le=10)
    run_timeout: int = Field(default=600, ge=10)
    run_queue_timeout: int = Field(default=300, ge=10)
    run_text_limit: int = Field(default=100000, ge=1000)
    run_event_limit: int = Field(default=2000, ge=100)
    run_event_ttl: int = Field(default=86400, ge=60)
    openai_api_key: str = Field(default="")
    openai_base_url: str = Field(default="https://api.openai.com/v1")
    openai_model: str = Field(default="gpt-4o-mini")
    # Both empty preserves the shared provider; partial overrides fail closed.
    embedding_base_url: str = ""
    embedding_api_key: str = Field(default="", repr=False, exclude=True)

    @property
    def embedding_endpoint(self) -> str:
        if self.embedding_base_url.strip() or self.embedding_api_key.strip():
            return self.embedding_base_url.strip().rstrip('/')
        return self.openai_base_url.rstrip('/')

    @property
    def embedding_key(self) -> str:
        if self.embedding_base_url.strip() or self.embedding_api_key.strip():
            return self.embedding_api_key.strip()
        return self.openai_api_key

    @property
    def embedding_provider_ready(self) -> bool:
        return bool(self.embedding_endpoint and self.embedding_key)

    # Optional: absolute path to `ffmpeg.exe` (Windows).
    # If empty, `stt` will fall back to `shutil.which("ffmpeg")`.
    ffmpeg_bin: str = Field(default="")

    # ── STT (speech-to-text) ──────────────────────────────
    # Default uses OpenAI Whisper-compatible `/audio/transcriptions`.
    stt_model: str = Field(default="whisper-1")
    stt_transcribe_path: str = Field(default="/audio/transcriptions")
    # If set, takes precedence over `openai_base_url + stt_transcribe_path`.
    stt_transcribe_url: str = Field(default="")
    stt_timeout_seconds: float = Field(default=120)

    # ── TTS (text-to-speech) ──────────────────────────────
    # Default uses OpenAI-compatible `/audio/speech`.
    tts_model: str = Field(default="tts-1")
    tts_voice: str = Field(default="alloy")
    tts_speech_path: str = Field(default="/audio/speech")
    # If set, takes precedence over `openai_base_url + tts_speech_path`.
    tts_speech_url: str = Field(default="")
    tts_response_format: str = Field(default="mp3")
    tts_timeout_seconds: float = Field(default=120)

    jwt_secret: str = Field(default="change-me-in-production-use-a-long-random-string")
    jwt_algorithm: str = Field(default="HS256")
    jwt_expire_minutes: int = Field(default=15, ge=2)
    refresh_expire_days: int = Field(default=7, ge=1, le=30)
    refresh_cookie_secure: bool = Field(default=False)
    auth_max_active_sessions_per_user: int = Field(default=20, ge=1)
    auth_allowed_origins: list[str] = Field(default_factory=lambda: [
        "http://localhost:5173", "http://127.0.0.1:5173",
    ])

    database_url: str = Field(
        default="sqlite+aiosqlite:///./ai_career.db",
        description="开发默认 SQLite；生产切换为 postgresql+asyncpg://user:pass@host/dbname",
    )

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


def get_settings() -> Settings:
    return Settings()
