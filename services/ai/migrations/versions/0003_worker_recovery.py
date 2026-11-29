"""Remember deferred index builds and identify individual quiz runs."""

import sqlalchemy as sa
from alembic import op

revision = "0003_ai_worker_recovery"
down_revision = "0002_ai_quiz_slot_meta"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("indexed_document_versions", sa.Column("document_id", sa.Uuid()), schema="ai")
    op.add_column(
        "indexed_document_versions",
        sa.Column("retry_after", sa.DateTime(timezone=True)),
        schema="ai",
    )
    op.add_column("messages", sa.Column("heartbeat_at", sa.DateTime(timezone=True)), schema="ai")
    op.add_column(
        "quiz_jobs",
        sa.Column("transient_retries", sa.Integer(), nullable=False, server_default=sa.text("0")),
        schema="ai",
    )
    op.add_column("quiz_jobs", sa.Column("run_id", sa.Uuid()), schema="ai")

    op.create_index(
        "ix_indexed_document_rebuild",
        "indexed_document_versions",
        ["status", "error_code", "retry_after"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_indexed_document_rebuild", table_name="indexed_document_versions", schema="ai"
    )
    op.drop_column("messages", "heartbeat_at", schema="ai")
    op.drop_column("quiz_jobs", "transient_retries", schema="ai")
    op.drop_column("quiz_jobs", "run_id", schema="ai")
    op.drop_column("indexed_document_versions", "retry_after", schema="ai")
    op.drop_column("indexed_document_versions", "document_id", schema="ai")
