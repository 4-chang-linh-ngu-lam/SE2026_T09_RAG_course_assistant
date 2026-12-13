from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, JSONBType, UpdatedAt, UUIDPrimaryKey


class ExamExportStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ExamExportJob(UUIDPrimaryKey, CreatedAt, UpdatedAt, Base):
    __tablename__ = "exam_export_jobs"
    __table_args__ = (
        Index("idx_exam_export_jobs_version", "activity_version_id", "created_at"),
        Index("idx_exam_export_jobs_queue", "status", "created_at"),
        Index("idx_exam_export_jobs_class", "school_id", "class_id", "created_at"),
    )

    school_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    class_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    activity_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("activities.id", ondelete="CASCADE"), nullable=False
    )
    activity_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("activity_versions.id", ondelete="RESTRICT"), nullable=False
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=ExamExportStatus.QUEUED
    )
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    forms_manifest_json: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, nullable=True)
    output_files_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONBType, nullable=False, default=list
    )
    compile_errors_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONBType, nullable=False, default=list
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
