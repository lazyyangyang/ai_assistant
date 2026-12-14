"""Add interview preparation snapshots and protected material references."""
from alembic import op
import sqlalchemy as sa

revision = "a016_interview_snapshots"
down_revision = "a015_upload_media_type"
branch_labels = None
depends_on = None


def common():
    return [sa.Column("id", sa.String(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())]


def upgrade():
    op.create_table("interview_snapshots", *common(),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("session_id", sa.String(), sa.ForeignKey("chat_sessions.id"), nullable=False),
        sa.Column("client_request_id", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("session_id"), sa.UniqueConstraint("user_id", "client_request_id"))
    op.create_index("ix_interview_snapshots_user_id", "interview_snapshots", ["user_id"])
    op.create_table("interview_materials", *common(),
        sa.Column("snapshot_id", sa.String(), sa.ForeignKey("interview_snapshots.id"), nullable=False),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("snapshot_id", "attachment_id"))
    op.create_index("ix_interview_materials_attachment_id", "interview_materials", ["attachment_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM interview_snapshots LIMIT 1")).first():
        raise RuntimeError("Refusing to delete interview history; disable the feature and retain these tables")
    op.drop_table("interview_materials")
    op.drop_table("interview_snapshots")
