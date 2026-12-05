from decimal import Decimal

from sqlalchemy import CheckConstraint, Float, Index, Integer, Numeric, SmallInteger, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, UUIDPrimaryKey


class GenerationProvenance(Base, UUIDPrimaryKey, CreatedAt):
    __tablename__ = "generation_provenance"
    __table_args__ = (
        CheckConstraint(
            "attempt >= 1 AND (seed IS NULL OR seed >= 0)", name="ck_provenance_attempt"
        ),
        CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0)"
            " AND (completion_tokens IS NULL OR completion_tokens >= 0)"
            " AND (reasoning_tokens IS NULL OR reasoning_tokens >= 0)"
            " AND (waited_ms IS NULL OR waited_ms >= 0) AND (latency_ms IS NULL OR latency_ms >= 0)",
            name="ck_provenance_counters",
        ),
        CheckConstraint("jsonb_typeof(flags_json) = 'array'", name="ck_provenance_flags"),
        CheckConstraint("cost_usd IS NULL OR cost_usd >= 0", name="ck_provenance_cost_usd"),
        CheckConstraint(
            "prompt_sha256 ~ '^[0-9a-f]{64}$' AND evidence_sha256 ~ '^[0-9a-f]{64}$'"
            " AND (raw_response_sha256 IS NULL OR raw_response_sha256 ~ '^[0-9a-f]{64}$')"
            " AND (model_sha256 IS NULL OR model_sha256 ~ '^[0-9a-f]{64}$')",
            name="ck_provenance_hashes",
        ),
    )

    task_name: Mapped[str] = mapped_column(String(64))
    task_version: Mapped[str] = mapped_column(String(64))
    prompt_sha256: Mapped[str] = mapped_column(String(64))
    evidence_sha256: Mapped[str] = mapped_column(String(64))
    raw_response_sha256: Mapped[str | None] = mapped_column(String(64))
    model_sha256: Mapped[str | None] = mapped_column(String(64))
    seed: Mapped[int | None]
    attempt: Mapped[int]
    outcome: Mapped[str] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    flags_json: Mapped[list[str]] = mapped_column(JSONB)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    waited_ms: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    provider_name: Mapped[str | None] = mapped_column(String(128))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 12))


class ExternalAIBudgetState(Base):
    __tablename__ = "external_ai_budget_state"
    __table_args__ = (
        CheckConstraint("singleton = 1", name="ck_external_ai_budget_singleton"),
        CheckConstraint("budget_usd > 0", name="ck_external_ai_budget_positive"),
        CheckConstraint("spent_usd >= 0 AND reserved_usd >= 0", name="ck_external_ai_budget_totals"),
        CheckConstraint("max_concurrent_requests BETWEEN 1 AND 8", name="ck_external_ai_budget_concurrency"),
        CheckConstraint("max_requests_per_minute BETWEEN 1 AND 60", name="ck_external_ai_budget_rpm"),
        CheckConstraint("alert_level IN (0, 50, 75, 90)", name="ck_external_ai_budget_alert_level"),
    )

    singleton: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    budget_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    max_concurrent_requests: Mapped[int] = mapped_column(SmallInteger)
    max_requests_per_minute: Mapped[int] = mapped_column(SmallInteger)
    provider_quota_verified: Mapped[int] = mapped_column(SmallInteger, default=0)
    billing_safety_confirmed: Mapped[int] = mapped_column(SmallInteger, default=0)
    provider_rpm_limit: Mapped[int | None] = mapped_column(Integer)
    provider_tpm_limit: Mapped[int | None] = mapped_column(Integer)
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    halted: Mapped[int] = mapped_column(SmallInteger, default=0)
    halt_reason: Mapped[str | None] = mapped_column(String(80))
    alert_level: Mapped[int] = mapped_column(SmallInteger, default=0)
    updated_at: Mapped[float] = mapped_column(Float)


class ExternalAIBudgetReservation(Base):
    __tablename__ = "external_ai_budget_reservations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RESERVED','SETTLED','REJECTED','UNKNOWN')",
            name="ck_external_ai_budget_reservation_status",
        ),
        CheckConstraint("estimate_usd >= 0", name="ck_external_ai_budget_estimate"),
        CheckConstraint("actual_usd IS NULL OR actual_usd >= 0", name="ck_external_ai_budget_actual"),
        CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0) AND "
            "(completion_tokens IS NULL OR completion_tokens >= 0) AND "
            "(reasoning_tokens IS NULL OR reasoning_tokens >= 0)",
            name="ck_external_ai_budget_tokens",
        ),
        CheckConstraint(
            "(billing_unit = 'token' AND unit_price_usd IS NULL) OR "
            "(billing_unit IN ('page','image','request') AND billable_units > 0 "
            "AND unit_price_usd IS NOT NULL AND unit_price_usd > 0)",
            name="ck_external_ai_budget_unit_price",
        ),
        Index("ix_external_ai_budget_reservation_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    estimate_usd: Mapped[Decimal] = mapped_column(Numeric(20, 12))
    actual_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 12))
    model: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(128))
    billing_unit: Mapped[str] = mapped_column(String(24), default="token")
    billable_units: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=0)
    unit_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 12))
    response_provider: Mapped[str | None] = mapped_column(String(128))
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    http_status: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str | None] = mapped_column(String(80))
    reconciled_by: Mapped[str | None] = mapped_column(String(120))
    reconciliation_note: Mapped[str | None] = mapped_column(String(64))
    reconciled_at: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[float] = mapped_column(Float)
