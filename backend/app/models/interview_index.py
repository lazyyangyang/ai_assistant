from sqlalchemy import ForeignKey, Integer, JSON, String, Text, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base


class InterviewIndex(Base):
    __tablename__ = "interview_indexes"
    __table_args__ = (UniqueConstraint("user_id", "attachment_id", "result_version", "config_hash"),
                     Index("ix_interview_indexes_work", "status", "lease_until"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"), index=True)
    result_version: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    generation: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str | None] = mapped_column(String(64))
    manifest_hash: Mapped[str | None] = mapped_column(String(64))
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)


class InterviewIndexChunk(Base):
    __tablename__ = "interview_index_chunks"
    __table_args__ = (UniqueConstraint("index_id", "ordinal"),)
    index_id: Mapped[str] = mapped_column(ForeignKey("interview_indexes.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(String(64))
    sources: Mapped[list] = mapped_column(JSON)
    vector: Mapped[list] = mapped_column(JSON)
