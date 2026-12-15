"""Cache machine readings of document figures used as tutor evidence (BUSINESS_RULES C7)."""

import sqlalchemy as sa
from alembic import op

revision = "0010_figure_readings"
down_revision = "0009_conversation_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "figure_readings",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("block_id", sa.String(length=128), nullable=False),
        sa.Column("image_sha256", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("figure_kind", sa.String(length=32), nullable=False),
        sa.Column("informative", sa.Boolean(), nullable=False),
        sa.Column("reading", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cache_key", name="uq_figure_readings_cache_key"),
        schema="ai",
    )
    op.create_index(
        "ix_figure_readings_doc_ver", "figure_readings", ["document_version_id"], unique=False, schema="ai"
    )


def downgrade() -> None:
    op.drop_index("ix_figure_readings_doc_ver", table_name="figure_readings", schema="ai")
    op.drop_table("figure_readings", schema="ai")
