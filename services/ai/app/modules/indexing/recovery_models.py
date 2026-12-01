from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class IndexRecoveryStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    WAITING_DOCUMENT = "WAITING_DOCUMENT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class IndexRecoveryJob(Base, UUIDPrimaryKey, CreatedAt, UpdatedAt):
    __tablename__ = "index_recovery_jobs"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_ai_index_recovery_attempts"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND result_index_ref IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND result_index_ref IS NULL)",
            name="ck_ai_index_recovery_result",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_index_recovery_error",
        ),
        CheckConstraint(
            "(lease_until IS NULL AND run_id IS NULL) OR "
            "(lease_until IS NOT NULL AND run_id IS NOT NULL)",
            name="ck_ai_index_recovery_lease",
        ),
        UniqueConstraint("recovery_key", name="uq_ai_index_recovery_key"),
        Index(
            "uq_ai_index_recovery_active_version",
            "document_version_id",
            unique=True,
            postgresql_where=text("status IN ('ACCEPTED','PROCESSING','WAITING_DOCUMENT')"),
        ),
        Index("ix_ai_index_recovery_queue", "status", "next_action_at", "created_at"),
    )

    recovery_key: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    expected_index_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    target_compatibility_id: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[IndexRecoveryStatus] = mapped_column(
        Enum(
            IndexRecoveryStatus,
            native_enum=False,
            create_constraint=True,
            name="ai_index_recovery_status",
        ),
        nullable=False,
        default=IndexRecoveryStatus.ACCEPTED,
        server_default=IndexRecoveryStatus.ACCEPTED.value,
    )
    document_job_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    result_index_ref: Mapped[str | None] = mapped_column(String(512))
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_action_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(80))
