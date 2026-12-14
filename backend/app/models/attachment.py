"""Persistent upload, processing and chat attachment records."""
from sqlalchemy import BigInteger, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Attachment(Base):
    __tablename__ = "attachments"
    __table_args__ = (
        Index("ix_attachments_user_id", "user_id"),
    )

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    filename: Mapped[str] = mapped_column(String())
    detected_media_type: Mapped[str | None] = mapped_column(String())
    size_bytes: Mapped[int] = mapped_column(BigInteger())
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str | None] = mapped_column(String())
    upload_status: Mapped[str] = mapped_column(String())
    parse_status: Mapped[str] = mapped_column(String())
    result_version: Mapped[int] = mapped_column(Integer())
    warnings: Mapped[list] = mapped_column(JSON())
    coverage: Mapped[dict] = mapped_column(JSON())
    deleted_at: Mapped[int | None] = mapped_column(Integer())


class AttachmentUpload(Base):
    __tablename__ = "attachment_uploads"
    __table_args__ = (
        UniqueConstraint("user_id", "client_upload_id"),
        UniqueConstraint("attachment_id"),
        Index("ix_attachment_uploads_expires_at", "expires_at"),
    )

    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    client_upload_id: Mapped[str] = mapped_column(String())
    declared_media_type: Mapped[str | None] = mapped_column(String(128))
    chunk_size: Mapped[int] = mapped_column(Integer())
    chunk_count: Mapped[int] = mapped_column(Integer())
    expires_at: Mapped[int] = mapped_column(Integer())
    reserved_bytes: Mapped[int] = mapped_column(BigInteger())
    state: Mapped[str] = mapped_column(String())
    version: Mapped[int] = mapped_column(Integer())


class AttachmentChunk(Base):
    __tablename__ = "attachment_chunks"
    __table_args__ = (
        UniqueConstraint("upload_id", "ordinal"),
    )

    upload_id: Mapped[str] = mapped_column(ForeignKey("attachment_uploads.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer())
    size_bytes: Mapped[int] = mapped_column(BigInteger())
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String())


class AttachmentJob(Base):
    __tablename__ = "attachment_jobs"
    __table_args__ = (
        UniqueConstraint("attachment_id", "kind", "generation"),
        Index("ix_attachment_jobs_status_lease_until", "status", "lease_until"),
    )

    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"))
    kind: Mapped[str] = mapped_column(String())
    generation: Mapped[int] = mapped_column(Integer())
    status: Mapped[str] = mapped_column(String())
    attempt: Mapped[int] = mapped_column(Integer())
    lease_owner: Mapped[str | None] = mapped_column(String())
    lease_token: Mapped[str | None] = mapped_column(String())
    lease_until: Mapped[int | None] = mapped_column(Integer())
    heartbeat: Mapped[int | None] = mapped_column(Integer())
    error: Mapped[str | None] = mapped_column(String())


class AttachmentSegment(Base):
    __tablename__ = "attachment_segments"
    __table_args__ = (
        UniqueConstraint("attachment_id", "result_version", "ordinal"),
    )

    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"))
    result_version: Mapped[int] = mapped_column(Integer())
    ordinal: Mapped[int] = mapped_column(Integer())
    page: Mapped[int | None] = mapped_column(Integer())
    section: Mapped[str | None] = mapped_column(String())
    text: Mapped[str] = mapped_column(Text())
    token_estimate: Mapped[int] = mapped_column(Integer())
    warnings: Mapped[list] = mapped_column(JSON())


class ChatMessageAttachment(Base):
    __tablename__ = "chat_message_attachments"
    __table_args__ = (
        UniqueConstraint("message_id", "attachment_id"),
        UniqueConstraint("message_id", "ordinal"),
        Index("ix_chat_message_attachments_attachment_id", "attachment_id"),
    )

    message_id: Mapped[str] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"))
    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"))
    result_version: Mapped[int] = mapped_column(Integer())
    ordinal: Mapped[int] = mapped_column(Integer())
    snapshot: Mapped[dict] = mapped_column(JSON())


class AttachmentChatRequest(Base):
    __tablename__ = "attachment_chat_requests"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id"),
        UniqueConstraint("message_id"),
    )

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    client_request_id: Mapped[str] = mapped_column(String())
    request_hash: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[str] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"))
    generation_status: Mapped[str] = mapped_column(String())
    context_usage: Mapped[dict] = mapped_column(JSON())
