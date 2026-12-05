"""Track provider-specific billable units in the shared external AI ledger."""

import sqlalchemy as sa
from alembic import op

revision = "0009_external_ai_billing_units"
down_revision = "0008_external_ai_budget_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "external_ai_budget_reservations",
        sa.Column("billing_unit", sa.String(24), nullable=False, server_default="token"),
        schema="ai",
    )
    op.add_column(
        "external_ai_budget_reservations",
        sa.Column("billable_units", sa.Numeric(20, 8), nullable=False, server_default="0"),
        schema="ai",
    )
    op.add_column(
        "external_ai_budget_reservations",
        sa.Column("unit_price_usd", sa.Numeric(20, 12), nullable=True),
        schema="ai",
    )
    op.create_check_constraint(
        "ck_external_ai_budget_billing_unit",
        "external_ai_budget_reservations",
        "billing_unit IN ('token','page','image','request') AND billable_units >= 0",
        schema="ai",
    )
    op.create_check_constraint(
        "ck_external_ai_budget_unit_price",
        "external_ai_budget_reservations",
        "(billing_unit = 'token' AND unit_price_usd IS NULL) OR "
        "(billing_unit IN ('page','image','request') AND billable_units > 0 "
        "AND unit_price_usd IS NOT NULL AND unit_price_usd > 0)",
        schema="ai",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_external_ai_budget_unit_price",
        "external_ai_budget_reservations",
        schema="ai",
        type_="check",
    )
    op.drop_constraint(
        "ck_external_ai_budget_billing_unit",
        "external_ai_budget_reservations",
        schema="ai",
        type_="check",
    )
    op.drop_column("external_ai_budget_reservations", "unit_price_usd", schema="ai")
    op.drop_column("external_ai_budget_reservations", "billable_units", schema="ai")
    op.drop_column("external_ai_budget_reservations", "billing_unit", schema="ai")
