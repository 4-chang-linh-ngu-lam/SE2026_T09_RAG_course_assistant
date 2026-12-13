"""Track index build attempts for bounded retry backoff."""

import sqlalchemy as sa
from alembic import op

revision = "0007_ai_index_build_attempts"
down_revision = "0006_ai_index_build_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "indexed_document_versions",
        sa.Column("build_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        schema="ai",
    )


def downgrade() -> None:
    op.drop_column("indexed_document_versions", "build_attempts", schema="ai")
