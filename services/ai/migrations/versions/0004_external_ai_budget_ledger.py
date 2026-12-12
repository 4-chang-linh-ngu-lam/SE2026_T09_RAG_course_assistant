"""Persist external inference reservations in the AI-owned database.

Revision ID: 0004_external_ai_budget_ledger
Revises: 0003_ai_worker_recovery
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_external_ai_budget_ledger"
down_revision = "0003_ai_worker_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "external_ai_budget_state",
        sa.Column("singleton", sa.SmallInteger(), primary_key=True),
        sa.Column("budget_usd", sa.Numeric(20, 12), nullable=False),
        sa.Column("max_concurrent_requests", sa.SmallInteger(), nullable=False),
        sa.Column("max_requests_per_minute", sa.SmallInteger(), nullable=False),
        sa.Column("provider_quota_verified", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("billing_safety_confirmed", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("provider_rpm_limit", sa.Integer()),
        sa.Column("provider_tpm_limit", sa.Integer()),
        sa.Column("spent_usd", sa.Numeric(20, 12), nullable=False, server_default="0"),
        sa.Column("reserved_usd", sa.Numeric(20, 12), nullable=False, server_default="0"),
        sa.Column("halted", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("halt_reason", sa.String(80)),
        sa.Column("alert_level", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.CheckConstraint("singleton = 1", name="ck_external_ai_budget_singleton"),
        sa.CheckConstraint("budget_usd > 0", name="ck_external_ai_budget_positive"),
        sa.CheckConstraint("spent_usd >= 0 AND reserved_usd >= 0", name="ck_external_ai_budget_totals"),
        sa.CheckConstraint(
            "max_concurrent_requests BETWEEN 1 AND 8", name="ck_external_ai_budget_concurrency"
        ),
        sa.CheckConstraint(
            "max_requests_per_minute BETWEEN 1 AND 60", name="ck_external_ai_budget_rpm"
        ),
        sa.CheckConstraint(
            "alert_level IN (0, 50, 75, 90)", name="ck_external_ai_budget_alert_level"
        ),
        schema="ai",
    )
    op.create_table(
        "external_ai_budget_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("estimate_usd", sa.Numeric(20, 12), nullable=False),
        sa.Column("actual_usd", sa.Numeric(20, 12)),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("billing_unit", sa.String(24), nullable=False, server_default="token"),
        sa.Column("billable_units", sa.Numeric(20, 8), nullable=False, server_default="0"),
        sa.Column("unit_price_usd", sa.Numeric(20, 12)),
        sa.Column("response_provider", sa.String(128)),
        sa.Column("prompt_tokens", sa.Integer()),
        sa.Column("completion_tokens", sa.Integer()),
        sa.Column("reasoning_tokens", sa.Integer()),
        sa.Column("http_status", sa.Integer()),
        sa.Column("reason", sa.String(80)),
        sa.Column("reconciled_by", sa.String(120)),
        sa.Column("reconciliation_note", sa.String(64)),
        sa.Column("reconciled_at", sa.Float()),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.CheckConstraint(
            "status IN ('RESERVED','SETTLED','REJECTED','UNKNOWN')",
            name="ck_external_ai_budget_reservation_status",
        ),
        sa.CheckConstraint("estimate_usd >= 0", name="ck_external_ai_budget_estimate"),
        sa.CheckConstraint(
            "actual_usd IS NULL OR actual_usd >= 0", name="ck_external_ai_budget_actual"
        ),
        sa.CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0) AND "
            "(completion_tokens IS NULL OR completion_tokens >= 0) AND "
            "(reasoning_tokens IS NULL OR reasoning_tokens >= 0)",
            name="ck_external_ai_budget_tokens",
        ),
        sa.CheckConstraint(
            "billing_unit IN ('token','page','image','request') AND billable_units >= 0",
            name="ck_external_ai_budget_billing_unit",
        ),
        sa.CheckConstraint(
            "(billing_unit = 'token' AND unit_price_usd IS NULL) OR "
            "(billing_unit IN ('page','image','request') AND billable_units > 0 "
            "AND unit_price_usd IS NOT NULL AND unit_price_usd > 0)",
            name="ck_external_ai_budget_unit_price",
        ),
        schema="ai",
    )
    op.create_index(
        "ix_external_ai_budget_reservation_created",
        "external_ai_budget_reservations",
        ["created_at"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_external_ai_budget_reservation_created",
        table_name="external_ai_budget_reservations",
        schema="ai",
    )
    op.drop_table("external_ai_budget_reservations", schema="ai")
    op.drop_table("external_ai_budget_state", schema="ai")
