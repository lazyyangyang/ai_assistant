"""Immutable preparation inputs, independent of task and index readiness."""
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class InterviewSnapshot(Base):
    __tablename__ = "interview_snapshots"
    __table_args__ = (UniqueConstraint("session_id"), UniqueConstraint("user_id", "client_request_id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id"))
    client_request_id: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)


class InterviewMaterial(Base):
    __tablename__ = "interview_materials"
    __table_args__ = (UniqueConstraint("snapshot_id", "attachment_id"),)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("interview_snapshots.id"))
    attachment_id: Mapped[str] = mapped_column(ForeignKey("attachments.id"), index=True)
    result_version: Mapped[int] = mapped_column(Integer)


class InterviewTurn(Base):
    __tablename__ = "interview_turns"
    __table_args__ = (UniqueConstraint("run_id", "attempt"),)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("interview_snapshots.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("chat_runs.id"))
    attempt: Mapped[int] = mapped_column(Integer)
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)


class InterviewReport(Base):
    __tablename__ = 'interview_reports'
    __table_args__ = (UniqueConstraint('run_id', 'attempt'),)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey('interview_snapshots.id'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('chat_runs.id'))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
