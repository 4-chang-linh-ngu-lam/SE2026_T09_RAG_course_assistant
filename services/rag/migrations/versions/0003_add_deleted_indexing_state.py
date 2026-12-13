"""Terminal DELETED state for derived indexing runs.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_document_indexing_run_status", "document_indexing_runs", schema="rag_data"
    )
    op.create_check_constraint(
        "ck_document_indexing_run_status",
        "document_indexing_runs",
        "status IN ('RUNNING', 'VERIFIED', 'FAILED', 'DELETED')",
        schema="rag_data",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_document_indexing_run_status", "document_indexing_runs", schema="rag_data"
    )
    op.create_check_constraint(
        "ck_document_indexing_run_status",
        "document_indexing_runs",
        "status IN ('RUNNING', 'VERIFIED', 'FAILED')",
        schema="rag_data",
    )
