"""Minimal append-only audit events with an explicit metadata allowlist."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .job_models import OperationAudit

ACTIONS = {
    "UPLOAD",
    "RETRY",
    "PUBLISH",
    "REVIEW",
    "DELETE",
    "RESTORE",
    "REAPER",
    "FENCE",
    "CLEANUP",
}
OUTCOMES = {
    "ACCEPTED",
    "REQUESTED",
    "SUCCEEDED",
    "FAILED",
    "NEEDS_REVIEW",
    "RETRY_SCHEDULED",
    "REQUEUED",
}
ACTOR_TYPES = {"INTERNAL_SERVICE", "USER", "WORKER", "SYSTEM"}
DETAIL_KEYS = {
    "version_id",
    "attempt_id",
    "error_code",
    "orphans",
    "missing_artifacts",
    "source_prefix",
    "points",
    "objects",
}


def _uuid(value):
    return (
        value
        if value is None or isinstance(value, uuid.UUID)
        else uuid.UUID(str(value))
    )


def _row(value):
    return {
        column.name: getattr(value, column.name) for column in value.__table__.columns
    }


def audit_event(
    *,
    action: str,
    outcome: str,
    actor_type: str,
    actor_id=None,
    tenant_id=None,
    document_id=None,
    job_id=None,
    reason_code: str | None = None,
    details: dict | None = None,
) -> OperationAudit:
    if (
        action not in ACTIONS
        or outcome not in OUTCOMES
        or actor_type not in ACTOR_TYPES
    ):
        raise ValueError("unsupported audit event")
    if reason_code is not None and not 1 <= len(reason_code) <= 64:
        raise ValueError("invalid audit reason")
    details = details or {}
    if set(details) - DETAIL_KEYS:
        raise ValueError("audit metadata contains a non-allowlisted field")
    normalized = {
        key: str(value) if isinstance(value, uuid.UUID) else value
        for key, value in details.items()
    }
    if any(
        not isinstance(value, (str, int, float, bool, type(None)))
        for value in normalized.values()
    ):
        raise ValueError("audit metadata must contain scalar values")
    return OperationAudit(
        action=action,
        outcome=outcome,
        actor_type=actor_type,
        actor_id=_uuid(actor_id),
        tenant_id=_uuid(tenant_id),
        document_id=_uuid(document_id),
        job_id=_uuid(job_id),
        reason_code=reason_code,
        details=normalized,
    )


class AuditService:
    def __init__(self, engine):
        self.engine = engine

    def record(self, **event) -> dict:
        value = audit_event(**event)
        with Session(self.engine) as session, session.begin():
            session.add(value)
            session.flush()
            return _row(value)

    def list(self, *, document_id=None, limit: int = 100) -> list[dict]:
        with Session(self.engine) as session:
            query = (
                select(OperationAudit)
                .order_by(OperationAudit.created_at.desc())
                .limit(limit)
            )
            if document_id is not None:
                query = query.where(OperationAudit.document_id == _uuid(document_id))
            return [_row(value) for value in session.scalars(query).all()]
