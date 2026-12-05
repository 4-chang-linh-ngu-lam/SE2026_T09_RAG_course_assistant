"""Preserve claim time separately from heartbeat for queue-age measurement.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ingestion_jobs",
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        schema="document",
    )
    op.execute(
        "UPDATE document.ingestion_jobs SET started_at = heartbeat_at "
        "WHERE started_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("ingestion_jobs", "started_at", schema="document")
