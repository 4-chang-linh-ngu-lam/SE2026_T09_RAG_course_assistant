from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from learning_service.db import Base

_JSON = JSON().with_variant(JSONB, "postgresql")


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint(
            "type IN ('SINGLE_CHOICE','MULTIPLE_CHOICE','TRUE_FALSE','SHORT_ESSAY')",
            name="ck_questions_type",
        ),
        CheckConstraint("status IN ('DRAFT','ACTIVE','ARCHIVED')", name="ck_questions_status"),
        Index("ix_questions_class_status", "classroom_id", "status"),
    )
    classroom_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    author_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'DRAFT'"))
    current_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))


class QuestionVersion(Base):
    __tablename__ = "question_versions"
    __table_args__ = (
        UniqueConstraint("question_id", "version_number", name="uq_question_versions_number"),
        ForeignKeyConstraint(["question_id"], ["learning.questions.id"], ondelete="RESTRICT"),
        CheckConstraint("version_number > 0", name="ck_question_versions_number"),
        CheckConstraint("max_score > 0", name="ck_question_versions_max_score"),
        CheckConstraint(
            "difficulty IS NULL OR difficulty IN ('biet','hieu','van_dung')",
            name="ck_question_versions_difficulty",
        ),
    )
    question_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(_JSON, nullable=False)
    answer_key: Mapped[dict[str, Any] | None] = mapped_column(_JSON)
    rubric: Mapped[dict[str, Any] | None] = mapped_column(_JSON)
    difficulty: Mapped[str | None] = mapped_column(String(16))
    source_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON, nullable=False, server_default=text("'[]'")
    )
    max_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)


class Topic(Base):
    __tablename__ = "topics"
    __table_args__ = (UniqueConstraint("classroom_id", "name", name="uq_topics_class_name"),)
    classroom_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class QuestionTopic(Base):
    __tablename__ = "question_topics"
    __table_args__ = (
        UniqueConstraint("question_id", "topic_id", name="uq_question_topics_pair"),
        ForeignKeyConstraint(["question_id"], ["learning.questions.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["topic_id"], ["learning.topics.id"], ondelete="RESTRICT"),
    )
    question_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    topic_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)


class Assessment(Base):
    __tablename__ = "assessments"
    __table_args__ = (
        CheckConstraint("status IN ('DRAFT','PUBLISHED','ARCHIVED')", name="ck_assessments_status"),
    )
    classroom_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    creator_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'DRAFT'"))
    current_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))


class AssessmentVersion(Base):
    __tablename__ = "assessment_versions"
    __table_args__ = (
        UniqueConstraint("assessment_id", "version_number", name="uq_assessment_versions_number"),
        ForeignKeyConstraint(["assessment_id"], ["learning.assessments.id"], ondelete="RESTRICT"),
        CheckConstraint("version_number > 0", name="ck_assessment_versions_number"),
    )
    assessment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    policy: Mapped[dict[str, Any]] = mapped_column(_JSON, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))


class AssessmentItem(Base):
    __tablename__ = "assessment_items"
    __table_args__ = (
        UniqueConstraint("assessment_version_id", "position", name="uq_assessment_items_position"),
        ForeignKeyConstraint(
            ["assessment_version_id"], ["learning.assessment_versions.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["question_version_id"], ["learning.question_versions.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("position >= 0", name="ck_assessment_items_position"),
        CheckConstraint("max_score > 0", name="ck_assessment_items_max_score"),
    )
    assessment_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    question_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    max_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        Index("uq_assignments_idempotency", "idempotency_key", unique=True),
        ForeignKeyConstraint(
            ["assessment_version_id"], ["learning.assessment_versions.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "status IN ('DRAFT','PUBLISHED','CLOSED','CANCELLED')", name="ck_assignments_status"
        ),
        CheckConstraint("max_attempts > 0", name="ck_assignments_max_attempts"),
        Index("ix_assignments_class_status_due", "classroom_id", "status", "due_at"),
    )
    assessment_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(160))
    classroom_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    opens_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    time_limit_seconds: Mapped[int | None] = mapped_column(Integer)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    allow_late_submission: Mapped[bool] = mapped_column(
        nullable=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'DRAFT'"))


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        ForeignKeyConstraint(["assignment_id"], ["learning.assignments.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["assessment_version_id"], ["learning.assessment_versions.id"], ondelete="RESTRICT"
        ),
        UniqueConstraint("idempotency_key", name="uq_attempts_idempotency"),
        CheckConstraint(
            "status IN ('IN_PROGRESS','SUBMITTED','GRADING','GRADED','PUBLISHED')",
            name="ck_attempts_status",
        ),
        Index("ix_attempts_user_assignment", "user_id", "assignment_id"),
        Index("ix_attempts_expiry_status", "status", "expires_at"),
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    assignment_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    assessment_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'IN_PROGRESS'")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submission_reason: Mapped[str | None] = mapped_column(String(16))
    question_order: Mapped[list[UUID]] = mapped_column(_JSON, nullable=False)
    option_order: Mapped[dict[str, list[str]]] = mapped_column(_JSON, nullable=False)


class AttemptAnswer(Base):
    __tablename__ = "attempt_answers"
    __table_args__ = (
        UniqueConstraint("attempt_id", "assessment_item_id", name="uq_attempt_answers_item"),
        ForeignKeyConstraint(["attempt_id"], ["learning.attempts.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["assessment_item_id"], ["learning.assessment_items.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("revision >= 1", name="ck_attempt_answers_revision"),
    )
    attempt_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    assessment_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    answer: Mapped[dict[str, Any]] = mapped_column(_JSON, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Grade(Base):
    __tablename__ = "grades"
    __table_args__ = (
        UniqueConstraint("attempt_id", "assessment_item_id", name="uq_grades_attempt_item"),
        ForeignKeyConstraint(["attempt_id"], ["learning.attempts.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["assessment_item_id"], ["learning.assessment_items.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("score >= 0", name="ck_grades_nonnegative"),
    )
    attempt_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    assessment_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    feedback: Mapped[str | None] = mapped_column(Text)
    graded_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GradeHistory(Base):
    __tablename__ = "grade_history"
    __table_args__ = (
        ForeignKeyConstraint(["grade_id"], ["learning.grades.id"], ondelete="RESTRICT"),
    )
    grade_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    old_score: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    new_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AIJob(Base):
    __tablename__ = "ai_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_learning_ai_jobs_idempotency"),
        CheckConstraint(
            "status IN ('PENDING','PROCESSING','SUCCEEDED','FAILED')",
            name="ck_learning_ai_jobs_status",
        ),
        Index("ix_learning_ai_jobs_due", "status", "next_action_at"),
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'PENDING'")
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    ai_job_id: Mapped[str | None] = mapped_column(String(200))
    request_payload: Mapped[dict[str, Any]] = mapped_column(_JSON, nullable=False)
    result_payload: Mapped[dict[str, Any] | None] = mapped_column(_JSON)
    error_code: Mapped[str | None] = mapped_column(String(80))
    next_action_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_learning_outbox_event_id"),
        CheckConstraint(
            "status IN ('PENDING','PROCESSING','DELIVERED','FAILED')",
            name="ck_learning_outbox_status",
        ),
        Index("ix_learning_outbox_due", "status", "next_action_at"),
    )
    event_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(_JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'PENDING'")
    )
    next_action_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class LearningProgress(Base):
    __tablename__ = "learning_progress"
    __table_args__ = (
        CheckConstraint(
            "attempts_count >= 0 AND correct_count >= 0", name="ck_learning_progress_counts"
        ),
        CheckConstraint("correct_count <= attempts_count", name="ck_learning_progress_correct"),
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    topic_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    attempts_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    correct_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
