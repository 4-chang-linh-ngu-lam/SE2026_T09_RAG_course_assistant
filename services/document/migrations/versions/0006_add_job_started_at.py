"""Preserve claim time separately from heartbeat for queue-age measurement.

Revision ID: data_0006
Revises: data_0005
"""

import sqlalchemy as sa
from alembic import op

revision = "data_0006"
down_revision = "data_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ingestion_jobs",
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        schema="document_data",
    )
    op.execute(
        "UPDATE document_data.ingestion_jobs SET started_at = heartbeat_at "
        "WHERE started_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("ingestion_jobs", "started_at", schema="document_data")
