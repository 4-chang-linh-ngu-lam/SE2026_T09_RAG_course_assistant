"""Wake Document's existing fenced worker using its durable ingestion rows."""

from uuid import UUID

from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    create_cloud_tasks_client,
    enqueue_job,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from document_service.config import settings
from document_service.ingestion_worker import _IDEMPOTENCY_REVIEW_REQUIRED
from document_service.models import IngestionJob


def dispatch_document(row_id: UUID, *, attempt: int = 0) -> None:
    target = JobTarget(
        settings.cloud_tasks_project,
        settings.cloud_tasks_region,
        settings.cloud_tasks_queue,
        settings.cloud_tasks_worker_job,
        settings.cloud_tasks_invoker_service_account,
    )
    client = create_cloud_tasks_client()
    try:
        enqueue_job(client, target, operation_id=str(row_id), dispatch_attempt=attempt)
    finally:
        client.transport.close()


def reconcile_due_documents(session: Session, *, attempt: int, limit: int = 100) -> tuple[int, int]:
    if not settings.cloud_tasks_dispatch_enabled:
        raise RuntimeError("Document Cloud Tasks dispatch is disabled")
    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("invalid reconciliation attempt")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("invalid reconciliation limit")
    ids = session.scalars(
        select(IngestionJob.id)
        .where(
            IngestionJob.next_action_at <= func.now(),
            IngestionJob.error_code.is_distinct_from(_IDEMPOTENCY_REVIEW_REQUIRED),
            or_(
                IngestionJob.status == "PENDING",
                and_(
                    IngestionJob.status == "PROCESSING",
                    or_(IngestionJob.lease_until.is_(None), IngestionJob.lease_until <= func.now()),
                ),
            ),
        )
        .order_by(IngestionJob.next_action_at, IngestionJob.created_at, IngestionJob.id)
        .limit(limit)
    ).all()
    sent = failed = 0
    for row_id in ids:
        try:
            dispatch_document(row_id, attempt=attempt)
        except TaskDispatchError:
            failed += 1
        else:
            sent += 1
    return sent, failed
