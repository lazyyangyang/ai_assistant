"""Keep the declared upload type for idempotent initialization."""
from alembic import op
import sqlalchemy as sa

revision = "a015_upload_media_type"
down_revision = "a014_attachments"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("attachment_uploads", sa.Column("declared_media_type", sa.String(128)))


def downgrade():
    op.drop_column("attachment_uploads", "declared_media_type")
