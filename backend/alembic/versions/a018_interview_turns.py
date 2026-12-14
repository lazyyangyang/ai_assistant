"""Persist retrieval inputs, prepared evidence and dispatch records per run attempt."""
from alembic import op
import sqlalchemy as sa

revision = 'a018_interview_turns'
down_revision = 'a017_interview_indexes'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('interview_turns',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('snapshot_id', sa.String(), sa.ForeignKey('interview_snapshots.id'), nullable=False),
        sa.Column('run_id', sa.String(), sa.ForeignKey('chat_runs.id'), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False), sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('status', sa.String(24), nullable=False), sa.Column('error_code', sa.String(64)),
        sa.Column('payload', sa.JSON(), nullable=False), sa.UniqueConstraint('run_id', 'attempt'))
    op.create_index('ix_interview_turns_snapshot_id', 'interview_turns', ['snapshot_id'])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM interview_turns LIMIT 1')).first():
        raise RuntimeError('Refusing to delete interview evidence history')
    op.drop_table('interview_turns')
