from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class LearningAIJobType(StrEnum):
    QUESTION_GENERATION = "QUESTION_GENERATION"
    ESSAY_GRADING = "ESSAY_GRADING"


class LearningAIJobStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class LearningAIJob(Base, UUIDPrimaryKey, CreatedAt, UpdatedAt):
    __tablename__ = "learning_ai_jobs"
    __table_args__ = (
        UniqueConstraint("local_job_id", name="uq_ai_learning_job_local_id"),
        UniqueConstraint("idempotency_key", name="uq_ai_learning_job_idempotency"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND result_json IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND result_json IS NULL)",
            name="ck_ai_learning_job_success_result",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_learning_job_failure_code",
        ),
        Index("ix_ai_learning_job_queue", "status", "next_action_at", "created_at"),
    )

    local_job_id: Mapped[UUID] = mapped_column(nullable=False)
    kind: Mapped[LearningAIJobType] = mapped_column(
        Enum(
            LearningAIJobType,
            native_enum=False,
            create_constraint=True,
            name="ai_learning_job_type",
        ),
        nullable=False,
    )
    status: Mapped[LearningAIJobStatus] = mapped_column(
        Enum(
            LearningAIJobStatus,
            native_enum=False,
            create_constraint=True,
            name="ai_learning_job_status",
        ),
        nullable=False,
        default=LearningAIJobStatus.ACCEPTED,
        server_default=LearningAIJobStatus.ACCEPTED.value,
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    result_json: Mapped[dict | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(80))
    run_id: Mapped[UUID | None]
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    next_action_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
