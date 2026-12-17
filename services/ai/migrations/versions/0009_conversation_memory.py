"""Add conversation memory_state_json column for provenance-bound compaction."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_conversation_memory"
down_revision = "0008_data_plane_generations_and_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("memory_state_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="ai",
    )


def downgrade() -> None:
    op.drop_column("conversations", "memory_state_json", schema="ai")
