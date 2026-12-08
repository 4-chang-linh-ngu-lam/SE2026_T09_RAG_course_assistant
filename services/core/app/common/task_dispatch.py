"""Bounded Core outbox worker wake-ups; database rows remain authoritative."""

from uuid import UUID

from lumi_service_auth.cloud_tasks import JobTarget, create_cloud_tasks_client, enqueue_job
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.config import settings


def dispatch_core_outbox(event_id: UUID, *, attempt: int = 0) -> None:
    target = JobTarget(
        settings.core_cloud_tasks_project,
        settings.core_cloud_tasks_region,
        settings.core_cloud_tasks_queue,
        settings.core_cloud_tasks_worker_job,
        settings.core_cloud_tasks_invoker_service_account,
    )
    client = create_cloud_tasks_client()
    try:
        enqueue_job(client, target, operation_id=str(event_id), dispatch_attempt=attempt)
    finally:
        client.transport.close()


def reconcile_core_outbox(session: Session, *, attempt: int, limit: int = 100) -> tuple[int, int]:
    """Wake due outbox work once; a later operator cycle may retry uncertain sends."""
    from lumi_service_auth.cloud_tasks import TaskDispatchError

    from app.common.outbox import NOTIFICATION_RECONCILIATION_HOLD, OutboxEvent

    if not settings.core_cloud_tasks_dispatch_enabled:
        raise RuntimeError("Core Cloud Tasks dispatch is disabled")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("invalid reconciliation limit")
    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("invalid reconciliation attempt")
    ids = session.scalars(
        select(OutboxEvent.id)
        .where(
            OutboxEvent.published_at.is_(None),
            OutboxEvent.last_error_code.is_distinct_from(NOTIFICATION_RECONCILIATION_HOLD),
            OutboxEvent.available_at <= func.now(),
        )
        .order_by(OutboxEvent.available_at, OutboxEvent.id)
        .limit(limit)
    ).all()
    sent = failed = 0
    for event_id in ids:
        try:
            dispatch_core_outbox(event_id, attempt=attempt)
        except TaskDispatchError:
            failed += 1
        else:
            sent += 1
    return sent, failed
