"""Lease and heartbeat fields for Document IDP workers.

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
        "document_versions",
        sa.Column("worker_id", sa.String(256), nullable=True),
        schema="document",
    )
    op.add_column(
        "document_versions",
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        schema="document",
    )
    op.add_column(
        "document_versions",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        schema="document",
    )
    op.create_index(
        "idx_document_version_lease_expiry",
        "document_versions",
        ["status", "lease_expires_at"],
        schema="document",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_document_version_lease_expiry",
        table_name="document_versions",
        schema="document",
    )
    op.drop_column("document_versions", "lease_expires_at", schema="document")
    op.drop_column("document_versions", "heartbeat_at", schema="document")
    op.drop_column("document_versions", "worker_id", schema="document")
