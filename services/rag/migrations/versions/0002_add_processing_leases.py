"""Lease and heartbeat fields for AI indexing workers.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_indexing_runs",
        sa.Column("worker_id", sa.String(256), nullable=True),
        schema="rag_data",
    )
    op.add_column(
        "document_indexing_runs",
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        schema="rag_data",
    )
    op.add_column(
        "document_indexing_runs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        schema="rag_data",
    )
    op.create_index(
        "idx_indexing_run_lease_expiry",
        "document_indexing_runs",
        ["status", "lease_expires_at"],
        schema="rag_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_indexing_run_lease_expiry",
        table_name="document_indexing_runs",
        schema="rag_data",
    )
    op.drop_column("document_indexing_runs", "lease_expires_at", schema="rag_data")
    op.drop_column("document_indexing_runs", "heartbeat_at", schema="rag_data")
    op.drop_column("document_indexing_runs", "worker_id", schema="rag_data")
