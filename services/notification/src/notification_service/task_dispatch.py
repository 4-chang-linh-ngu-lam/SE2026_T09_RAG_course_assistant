"""Wake bounded notification workers after durable inbox/job persistence."""

from uuid import UUID

from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    create_cloud_tasks_client,
    enqueue_job,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from notification_service.config import settings
from notification_service.models import NotificationJob


def dispatch_notification(event_id: UUID, *, attempt: int = 0) -> None:
    if not settings.cloud_tasks_dispatch_enabled:
        return
    target = JobTarget(
        settings.cloud_tasks_project,
        settings.cloud_tasks_region,
        settings.cloud_tasks_queue,
        settings.cloud_tasks_worker_job,
        settings.cloud_tasks_invoker_service_account,
    )
    try:
        client = create_cloud_tasks_client()
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise TaskDispatchError("Cloud Tasks client is unavailable") from exc
    try:
        enqueue_job(client, target, operation_id=str(event_id), dispatch_attempt=attempt)
    finally:
        transport = getattr(client, "transport", None)
        if transport is not None:
            transport.close()


def reconcile_due_notifications(session: Session, *, attempt: int, limit: int = 100) -> tuple[int, int]:
    """Wake due durable jobs once; run only from an explicit bounded trigger.

    The attempt is supplied by the operator or a durable scheduler cycle, so an
    ambiguous enqueue can be retried with the same identity. Workers still own
    the lease, fencing, and idempotent side effects.
    """
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("reconciliation limit must be in 1..1000")
    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("reconciliation attempt must be in 1..1000000")
    if not settings.cloud_tasks_dispatch_enabled:
        raise RuntimeError("Cloud Tasks dispatch is disabled")
    event_ids = session.scalars(
        select(NotificationJob.event_id)
        .where(
            or_(
                and_(NotificationJob.status == "PENDING", NotificationJob.next_action_at <= func.now()),
                and_(
                    NotificationJob.status == "PROCESSING",
                    NotificationJob.lease_until.is_not(None),
                    NotificationJob.lease_until <= func.now(),
                ),
            )
        )
        .order_by(NotificationJob.next_action_at, NotificationJob.event_id)
        .limit(limit)
    ).all()
    sent = failed = 0
    for event_id in event_ids:
        try:
            dispatch_notification(event_id, attempt=attempt)
        except TaskDispatchError:
            failed += 1
        else:
            sent += 1
    return sent, failed
