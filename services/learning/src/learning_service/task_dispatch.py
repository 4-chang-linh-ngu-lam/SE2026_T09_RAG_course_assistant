"""Explicit wake-ups for Learning's existing durable job and outbox rows."""

from datetime import datetime
from uuid import UUID

from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    create_cloud_tasks_client,
    enqueue_job,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from learning_service.config import settings
from learning_service.models import AIJob, Attempt, OutboxEvent


def dispatch_learning(
    kind: str, row_id: UUID, *, attempt: int = 0, schedule_time: datetime | None = None
) -> None:
    if kind not in {"ai", "outbox", "deadline"}:
        raise ValueError("invalid Learning job kind")
    target = JobTarget(
        settings.cloud_tasks_project,
        settings.cloud_tasks_region,
        settings.cloud_tasks_queue,
        settings.cloud_tasks_worker_job,
        settings.cloud_tasks_invoker_service_account,
    )
    client = create_cloud_tasks_client()
    try:
        enqueue_job(
            client, target, operation_id=f"{kind}:{row_id}", dispatch_attempt=attempt,
            schedule_time=schedule_time,
        )
    finally:
        client.transport.close()


def reconcile_due_learning(session: Session, *, attempt: int, limit: int = 100) -> tuple[int, int]:
    if not settings.cloud_tasks_dispatch_enabled:
        raise RuntimeError("Learning Cloud Tasks dispatch is disabled")
    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("invalid reconciliation attempt")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("invalid reconciliation limit")
    ai_ids = session.scalars(
        select(AIJob.id)
        .where(
            or_(
                and_(AIJob.status == "PENDING", AIJob.next_action_at <= func.now()),
                and_(AIJob.status == "PROCESSING", AIJob.lease_until <= func.now()),
            )
        )
        .order_by(AIJob.next_action_at, AIJob.id)
        .limit(limit)
    ).all()
    outbox_ids = session.scalars(
        select(OutboxEvent.id)
        .where(
            OutboxEvent.status.in_(["PENDING", "PROCESSING"]),
            OutboxEvent.next_action_at <= func.now(),
        )
        .order_by(OutboxEvent.next_action_at, OutboxEvent.id)
        .limit(max(0, limit - len(ai_ids)))
    ).all()
    deadline_ids = session.scalars(
        select(Attempt.id)
        .where(Attempt.status == "IN_PROGRESS", Attempt.expires_at <= func.now())
        .order_by(Attempt.expires_at, Attempt.id)
        .limit(max(0, limit - len(ai_ids) - len(outbox_ids)))
    ).all()
    sent = failed = 0
    for kind, ids in (("ai", ai_ids), ("outbox", outbox_ids), ("deadline", deadline_ids)):
        for row_id in ids:
            try:
                dispatch_learning(kind, row_id, attempt=attempt)
            except TaskDispatchError:
                failed += 1
            else:
                sent += 1
    return sent, failed
