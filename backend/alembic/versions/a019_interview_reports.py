"""Persist frozen report inputs, separate scoring, and validated report results."""
from alembic import op
import sqlalchemy as sa

revision = 'a019_interview_reports'
down_revision = 'a018_interview_turns'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('interview_reports',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('snapshot_id', sa.String(), sa.ForeignKey('interview_snapshots.id'), nullable=False),
        sa.Column('run_id', sa.String(), sa.ForeignKey('chat_runs.id'), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False), sa.Column('status', sa.String(24), nullable=False),
        sa.Column('error_code', sa.String(64)), sa.Column('payload', sa.JSON(), nullable=False),
        sa.UniqueConstraint('run_id', 'attempt'))
    op.create_index('ix_interview_reports_snapshot_id', 'interview_reports', ['snapshot_id'])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM interview_reports LIMIT 1')).first():
        raise RuntimeError('Refusing to delete interview report history')
    op.drop_table('interview_reports')
