"""Record provider and reported currency cost with generation provenance."""

import sqlalchemy as sa
from alembic import op

revision = "0007_openrouter_cost_accounting"
down_revision = "0006_index_recovery_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generation_provenance",
        sa.Column("provider_name", sa.String(length=128), nullable=True),
        schema="ai",
    )
    op.add_column(
        "generation_provenance",
        sa.Column("cost_usd", sa.Numeric(precision=20, scale=12), nullable=True),
        schema="ai",
    )
    op.add_column(
        "generation_provenance",
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        schema="ai",
    )
    op.create_check_constraint(
        "ck_provenance_reasoning_tokens",
        "generation_provenance",
        "reasoning_tokens IS NULL OR reasoning_tokens >= 0",
        schema="ai",
    )
    op.create_check_constraint(
        "ck_provenance_cost_usd",
        "generation_provenance",
        "cost_usd IS NULL OR cost_usd >= 0",
        schema="ai",
    )


def downgrade() -> None:
    op.drop_constraint("ck_provenance_cost_usd", "generation_provenance", schema="ai")
    op.drop_constraint(
        "ck_provenance_reasoning_tokens", "generation_provenance", schema="ai"
    )
    op.drop_column("generation_provenance", "reasoning_tokens", schema="ai")
    op.drop_column("generation_provenance", "cost_usd", schema="ai")
    op.drop_column("generation_provenance", "provider_name", schema="ai")
