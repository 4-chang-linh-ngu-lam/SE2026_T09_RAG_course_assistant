"""Transactional job claiming, retries and lease recovery."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from .audit import audit_event
from .job_models import IngestionJob

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED"}
VALID_JOB_STATUSES = {
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "NEEDS_REVIEW",
    "CANCELLED",
}


class QueueBackpressureError(RuntimeError):
    pass


def _uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _row(job: IngestionJob) -> dict:
    return {column.name: getattr(job, column.name) for column in job.__table__.columns}


class JobRepository:
    def __init__(
        self,
        engine,
        *,
        per_tenant_running: int = 1,
        global_running: int = 4,
        per_tenant_queued: int = 20,
        global_queued: int = 100,
        audit_enabled: bool = True,
    ):
        if per_tenant_running < 1 or global_running < per_tenant_running:
            raise ValueError("invalid worker concurrency limits")
        if per_tenant_queued < 1 or global_queued < per_tenant_queued:
            raise ValueError("invalid worker queue limits")
        self.engine = engine
        self.per_tenant_running = per_tenant_running
        self.global_running = global_running
        self.per_tenant_queued = per_tenant_queued
        self.global_queued = global_queued
        self.audit_enabled = audit_enabled

    def enqueue(
        self,
        *,
        job_type: str,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str | None,
        tenant_id: uuid.UUID | str,
        payload: dict,
        priority: int = 100,
        max_attempts: int = 3,
        job_id: uuid.UUID | str | None = None,
        audit=None,
    ) -> dict:
        if job_type not in {"UPLOAD", "RETRY_IDP", "RETRY_INDEXING", "DELETE"}:
            raise ValueError("unsupported job type")
        if not 0 <= priority <= 1000 or not 1 <= max_attempts <= 20:
            raise ValueError("invalid priority or attempt limit")
        job = IngestionJob(
            id=_uuid(job_id) if job_id else uuid.uuid4(),
            document_id=_uuid(document_id),
            version_id=_uuid(version_id) if version_id else None,
            job_type=job_type,
            tenant_id=_uuid(tenant_id),
            payload=payload,
            priority=priority,
            max_attempts=max_attempts,
        )
        with Session(self.engine) as session, session.begin():
            session.execute(select(func.pg_advisory_xact_lock(1735292741, 1)))
            queued = session.scalar(
                select(func.count(IngestionJob.id)).where(
                    IngestionJob.status == "QUEUED"
                )
            )
            tenant_queued = session.scalar(
                select(func.count(IngestionJob.id)).where(
                    IngestionJob.status == "QUEUED",
                    IngestionJob.tenant_id == job.tenant_id,
                )
            )
            if queued >= self.global_queued or tenant_queued >= self.per_tenant_queued:
                raise QueueBackpressureError("ingestion queue is at capacity")
            session.add(job)
            if audit is not None:
                session.add(audit)
            session.flush()
            return _row(job)

    def assert_capacity(self, tenant_id: uuid.UUID | str) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(select(func.pg_advisory_xact_lock(1735292741, 1)))
            queued = session.scalar(
                select(func.count(IngestionJob.id)).where(
                    IngestionJob.status == "QUEUED"
                )
            )
            tenant_queued = session.scalar(
                select(func.count(IngestionJob.id)).where(
                    IngestionJob.status == "QUEUED",
                    IngestionJob.tenant_id == _uuid(tenant_id),
                )
            )
            if queued >= self.global_queued or tenant_queued >= self.per_tenant_queued:
                raise QueueBackpressureError("ingestion queue is at capacity")

    def get(self, job_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(IngestionJob, _uuid(job_id))
            return _row(value) if value else None

    def list(self, *, limit: int = 100, status: str | None = None) -> list[dict]:
        query = select(IngestionJob)
        if status is not None:
            normalized = status.strip().upper()
            if normalized not in VALID_JOB_STATUSES:
                raise ValueError(f"unsupported job status: {status}")
            query = query.where(IngestionJob.status == normalized)
        with Session(self.engine) as session:
            values = session.scalars(
                query.order_by(IngestionJob.created_at.desc()).limit(limit)
            ).all()
            return [_row(value) for value in values]

    def claim(self, *, worker_id: str, lease_seconds: int) -> dict | None:
        if lease_seconds < 3:
            raise ValueError("lease must be at least three seconds")
        now = datetime.now(UTC)
        expiry = now + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            session.execute(select(func.pg_advisory_xact_lock(1735292741, 1)))
            running = session.scalar(
                select(func.count(IngestionJob.id)).where(
                    IngestionJob.status == "RUNNING"
                )
            )
            if running >= self.global_running:
                return None
            running_job = aliased(IngestionJob)
            tenant_has_capacity = (
                select(func.count(running_job.id))
                .where(
                    running_job.status == "RUNNING",
                    running_job.tenant_id == IngestionJob.tenant_id,
                )
                .scalar_subquery()
                < self.per_tenant_running
            )
            conditions = [
                IngestionJob.status == "QUEUED",
                IngestionJob.available_at <= now,
                IngestionJob.attempts < IngestionJob.max_attempts,
                tenant_has_capacity,
            ]
            job = session.scalar(
                select(IngestionJob)
                .where(*conditions)
                .order_by(
                    IngestionJob.priority,
                    IngestionJob.available_at,
                    IngestionJob.created_at,
                )
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                return None
            job.status = "RUNNING"
            job.attempts += 1
            job.attempt_token = uuid.uuid4()
            job.worker_id = worker_id
            job.heartbeat_at = now
            job.started_at = now
            job.lease_expires_at = expiry
            job.updated_at = now
            session.flush()
            return _row(job)

    def heartbeat(
        self,
        job_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        lease_seconds: int,
    ) -> None:
        expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.attempt_token != _uuid(attempt_token)
                or job.status != "RUNNING"
            ):
                raise RuntimeError("worker lost job lease")
            job.heartbeat_at = func.now()
            job.lease_expires_at = expiry
            job.updated_at = func.now()

    def _audit(self, session, job, action, outcome, *, result=None, error_code=None):
        if not self.audit_enabled:
            return
        details = {}
        if result and result.get("document_version_id"):
            details["version_id"] = result["document_version_id"]
        if error_code:
            details["error_code"] = error_code
        session.add(
            audit_event(
                action=action,
                outcome=outcome,
                actor_type="WORKER",
                tenant_id=job.tenant_id,
                document_id=job.document_id,
                job_id=job.id,
                details=details,
            )
        )

    def complete(
        self, job_id: uuid.UUID | str, attempt_token: uuid.UUID | str, *, result: dict
    ) -> None:
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.attempt_token != _uuid(attempt_token)
                or job.status != "RUNNING"
            ):
                raise RuntimeError("stale worker cannot complete job")
            job.status = "SUCCEEDED"
            job.result = result
            if job.version_id is None and result.get("document_version_id"):
                job.version_id = _uuid(result["document_version_id"])
            job.error_code = None
            job.finished_at = func.now()
            job.lease_expires_at = None
            job.updated_at = func.now()
            self._audit(
                session,
                job,
                "DELETE" if job.job_type == "DELETE" else "PUBLISH",
                "SUCCEEDED",
                result=result,
            )

    def needs_review(
        self, job_id: uuid.UUID | str, attempt_token: uuid.UUID | str, *, result: dict
    ) -> None:
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.attempt_token != _uuid(attempt_token)
                or job.status != "RUNNING"
            ):
                raise RuntimeError("stale worker cannot mark review")
            job.status = "NEEDS_REVIEW"
            job.result = result
            if job.version_id is None and result.get("document_version_id"):
                job.version_id = _uuid(result["document_version_id"])
            job.error_code = "QUALITY_GATE"
            job.finished_at = func.now()
            job.lease_expires_at = None
            job.updated_at = func.now()
            self._audit(session, job, "REVIEW", "NEEDS_REVIEW", result=result)

    def retryable(
        self,
        job_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        error_code: str,
        delay_seconds: int,
    ) -> None:
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.attempt_token != _uuid(attempt_token)
                or job.status != "RUNNING"
            ):
                raise RuntimeError("stale worker cannot retry job")
            if job.attempts >= job.max_attempts:
                job.status = "FAILED"
                job.finished_at = func.now()
            else:
                job.status = "QUEUED"
                job.available_at = datetime.now(UTC) + timedelta(seconds=delay_seconds)
                job.started_at = None
            job.error_code = error_code[:128]
            job.attempt_token = None
            job.worker_id = None
            job.lease_expires_at = None
            job.updated_at = func.now()
            self._audit(
                session, job, "RETRY", "RETRY_SCHEDULED", error_code=error_code[:128]
            )

    def terminal(
        self,
        job_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        error_code: str,
    ) -> None:
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.attempt_token != _uuid(attempt_token)
                or job.status != "RUNNING"
            ):
                raise RuntimeError("stale worker cannot fail job")
            job.status = "FAILED"
            job.error_code = error_code[:128]
            job.finished_at = func.now()
            job.lease_expires_at = None
            job.updated_at = func.now()
            action = job.job_type if job.job_type in {"DELETE"} else "RETRY"
            self._audit(session, job, action, "FAILED", error_code=error_code[:128])

    def retry(self, job_id: uuid.UUID | str, *, job_type: str, audit=None) -> dict:
        if job_type not in {"RETRY_IDP", "RETRY_INDEXING"}:
            raise ValueError("retry job type must be IDP or indexing")
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if job is None:
                raise ValueError("job not found")
            if job_type == "RETRY_INDEXING" and job.status != "FAILED":
                raise ValueError("only failed indexing jobs can retry")
            if job_type == "RETRY_IDP" and job.status not in {"FAILED", "NEEDS_REVIEW"}:
                raise ValueError("job is not retryable")
            job.job_type = job_type
            job.status = "QUEUED"
            job.attempts = 0
            job.error_code = None
            job.available_at = datetime.now(UTC)
            job.finished_at = None
            job.attempt_token = None
            job.worker_id = None
            job.heartbeat_at = None
            job.started_at = None
            job.lease_expires_at = None
            job.updated_at = func.now()
            if audit is not None:
                session.add(audit)
            session.flush()
            return _row(job)

    def fence(
        self,
        job_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        reason_code: str,
        requeue: bool = True,
    ) -> dict:
        with Session(self.engine) as session, session.begin():
            job = session.get(IngestionJob, _uuid(job_id), with_for_update=True)
            if (
                job is None
                or job.status != "RUNNING"
                or job.attempt_token != _uuid(attempt_token)
            ):
                raise ValueError("only the expected running attempt can be fenced")
            if job.job_type == "DELETE":
                raise ValueError("delete jobs require deletion-specific cancellation")
            job.status = "QUEUED" if requeue else "FAILED"
            job.error_code = "MANUAL_FENCED"
            job.attempt_token = None
            job.worker_id = None
            job.heartbeat_at = None
            job.started_at = None
            job.lease_expires_at = None
            job.available_at = datetime.now(UTC)
            job.finished_at = None if requeue else func.now()
            job.updated_at = func.now()
            session.add(
                audit_event(
                    action="FENCE",
                    outcome="REQUEUED" if requeue else "FAILED",
                    actor_type="SYSTEM",
                    tenant_id=job.tenant_id,
                    document_id=job.document_id,
                    job_id=job.id,
                    reason_code=reason_code,
                )
            )
            session.flush()
            return _row(job)

    def requeue_expired(self) -> list[uuid.UUID]:
        with Session(self.engine) as session, session.begin():
            jobs = session.scalars(
                select(IngestionJob)
                .where(
                    IngestionJob.status == "RUNNING",
                    IngestionJob.lease_expires_at < datetime.now(UTC),
                )
                .with_for_update(skip_locked=True)
            ).all()
            for job in jobs:
                if job.attempts >= job.max_attempts:
                    job.status = "FAILED"
                    job.finished_at = func.now()
                else:
                    job.status = "QUEUED"
                    job.available_at = datetime.now(UTC) + timedelta(
                        seconds=min(60, 2**job.attempts)
                    )
                    job.started_at = None
                job.error_code = "LEASE_EXPIRED"
                job.attempt_token = None
                job.worker_id = None
                job.lease_expires_at = None
                job.updated_at = func.now()
                outcome = "FAILED" if job.status == "FAILED" else "REQUEUED"
                self._audit(session, job, "REAPER", outcome, error_code="LEASE_EXPIRED")
            session.flush()
            return [job.id for job in jobs]

    def counts(self) -> dict:
        with Session(self.engine) as session:
            rows = session.execute(
                select(IngestionJob.status, func.count()).group_by(IngestionJob.status)
            ).all()
            oldest = session.scalar(
                select(func.min(IngestionJob.created_at)).where(
                    IngestionJob.status == "QUEUED"
                )
            )
            return {
                "by_status": {status: count for status, count in rows},
                "oldest_queued_seconds": (
                    (datetime.now(UTC) - oldest).total_seconds() if oldest else 0.0
                ),
            }
