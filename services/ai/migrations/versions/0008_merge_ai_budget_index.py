"""Merge the external inference ledger and durable index-build migration branches."""

revision = "0008_ai_merge_budget_index"
down_revision = ("0004_external_ai_budget_ledger", "0007_ai_index_build_attempts")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
