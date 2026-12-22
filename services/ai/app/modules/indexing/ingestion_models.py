from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class IngestionJobStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class IngestionJob(Base, UUIDPrimaryKey, CreatedAt, UpdatedAt):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        UniqueConstraint("local_job_id", name="uq_ai_ingestion_local_job"),
        UniqueConstraint("idempotency_key", name="uq_ai_ingestion_idempotency"),
        Index("ix_ai_ingestion_queue", "status", "next_action_at", "created_at"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND index_ref IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND index_ref IS NULL)",
            name="ck_ai_ingestion_success_result",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_ingestion_failure_code",
        ),
    )

    local_job_id: Mapped[UUID] = mapped_column(nullable=False)
    document_id: Mapped[UUID] = mapped_column(nullable=False)
    version_id: Mapped[UUID] = mapped_column(nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    file_url: Mapped[str] = mapped_column(Text, nullable=False)
    file_headers: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[IngestionJobStatus] = mapped_column(
        Enum(
            IngestionJobStatus,
            native_enum=False,
            create_constraint=True,
            length=16,
            name="ai_ingestion_job_status",
        ),
        nullable=False,
        default=IngestionJobStatus.ACCEPTED,
        server_default=IngestionJobStatus.ACCEPTED.value,
    )
    run_id: Mapped[UUID | None]
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    next_action_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    index_ref: Mapped[str | None] = mapped_column(String(512))
    error_code: Mapped[str | None] = mapped_column(String(64))
