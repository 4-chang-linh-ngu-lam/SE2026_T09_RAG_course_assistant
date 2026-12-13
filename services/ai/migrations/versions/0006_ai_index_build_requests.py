"""Queue index builds for ai-worker instead of building inside the request."""

import sqlalchemy as sa
from alembic import op

revision = "0006_ai_index_build_requests"
down_revision = "0005_ai_exam_blueprint_cache"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Set by POST /index/build (and by a request that meets a grant with no row);
    # ai-worker builds the version and clears it. A READY row keeps serving meanwhile.
    op.add_column(
        "indexed_document_versions",
        sa.Column("build_requested_at", sa.DateTime(timezone=True)),
        schema="ai",
    )
    op.create_index(
        "ix_indexed_document_build_requested",
        "indexed_document_versions",
        ["build_requested_at"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_indexed_document_build_requested",
        table_name="indexed_document_versions",
        schema="ai",
    )
    op.drop_column("indexed_document_versions", "build_requested_at", schema="ai")
