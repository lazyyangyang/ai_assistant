"""Versioned interview indexes; unpublished chunks remain invisible."""
from alembic import op
import sqlalchemy as sa

revision = "a017_interview_indexes"
down_revision = "a016_interview_snapshots"
branch_labels = None
depends_on = None


def common():
    return [sa.Column("id", sa.String(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())]


def upgrade():
    op.create_table("interview_indexes", *common(),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("attachment_id", sa.String(), sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("result_version", sa.Integer(), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False), sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False), sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False), sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_until", sa.Integer()), sa.Column("error_code", sa.String(64)),
        sa.Column("content_hash", sa.String(64)), sa.Column("manifest_hash", sa.String(64)),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.UniqueConstraint("user_id", "attachment_id", "result_version", "config_hash"))
    op.create_index("ix_interview_indexes_attachment_id", "interview_indexes", ["attachment_id"])
    op.create_index("ix_interview_indexes_work", "interview_indexes", ["status", "lease_until"])
    op.create_table("interview_index_chunks", *common(),
        sa.Column("index_id", sa.String(), sa.ForeignKey("interview_indexes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False), sa.Column("text", sa.Text(), nullable=False),
        sa.Column("text_hash", sa.String(64), nullable=False), sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("vector", sa.JSON(), nullable=False), sa.UniqueConstraint("index_id", "ordinal"))
    op.create_index("ix_interview_index_chunks_index_id", "interview_index_chunks", ["index_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM interview_indexes LIMIT 1")).first():
        raise RuntimeError("Refusing to remove index history; disable indexing and retain tables")
    op.drop_table("interview_index_chunks")
    op.drop_table("interview_indexes")
