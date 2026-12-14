"""Create attachment records without rewriting existing chat history."""
from alembic import op
import sqlalchemy as sa

revision = "a014_attachments"
down_revision = "a013_chat_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "attachments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("detected_media_type", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(), nullable=True),
        sa.Column("upload_status", sa.String(), nullable=False),
        sa.Column("parse_status", sa.String(), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=False),
        sa.Column("deleted_at", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_attachments_user_id", "attachments", ["user_id"])
    op.create_table(
        "attachment_uploads",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_upload_id", sa.String(), nullable=False),
        sa.Column("chunk_size", sa.Integer(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("reserved_bytes", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "client_upload_id"),
        sa.UniqueConstraint("attachment_id"),
    )
    op.create_index("ix_attachment_uploads_expires_at", "attachment_uploads", ["expires_at"])
    op.create_table(
        "attachment_chunks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("upload_id", sa.String(), sa.ForeignKey("attachment_uploads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("upload_id", "ordinal"),
    )
    op.create_table(
        "attachment_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(), nullable=True),
        sa.Column("lease_token", sa.String(), nullable=True),
        sa.Column("lease_until", sa.Integer(), nullable=True),
        sa.Column("heartbeat", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("attachment_id", "kind", "generation"),
    )
    op.create_index("ix_attachment_jobs_status_lease_until", "attachment_jobs", ["status","lease_until"])
    op.create_table(
        "attachment_segments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.String(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("attachment_id", "result_version", "ordinal"),
    )
    op.create_table(
        "chat_message_attachments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("message_id", sa.String(), sa.ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("message_id", "attachment_id"),
        sa.UniqueConstraint("message_id", "ordinal"),
    )
    op.create_index("ix_chat_message_attachments_attachment_id", "chat_message_attachments", ["attachment_id"])
    op.create_table(
        "attachment_chat_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_request_id", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("message_id", sa.String(), sa.ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("generation_status", sa.String(), nullable=False),
        sa.Column("context_usage", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "client_request_id"),
        sa.UniqueConstraint("message_id"),
    )


def downgrade():
    op.drop_table("attachment_chat_requests")
    op.drop_table("chat_message_attachments")
    op.drop_table("attachment_segments")
    op.drop_table("attachment_jobs")
    op.drop_table("attachment_chunks")
    op.drop_table("attachment_uploads")
    op.drop_table("attachments")
