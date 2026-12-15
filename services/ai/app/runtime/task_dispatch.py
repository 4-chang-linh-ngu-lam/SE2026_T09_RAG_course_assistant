"""Durable Cloud Tasks wake-ups for AI ingestion jobs."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    create_cloud_tasks_client,
    dispatch_cycle_id,
    enqueue_job,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import and_, event, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.common.logging import logger

_TRACKED_INGESTION_IDS = "lumi_ai_pending_ingestion_wakeups"


class AICloudTasksSettings(BaseSettings):
    enabled: bool = False
    project: str = ""
    region: str = ""
    queue: str = ""
    worker_job: str = ""
    invoker_service_account: str = ""

    model_config = SettingsConfigDict(env_prefix="AI_CLOUD_TASKS_", extra="ignore")

    def target(self) -> JobTarget:
        if not self.enabled:
            raise RuntimeError("AI Cloud Tasks dispatch is disabled")
        return JobTarget(
            self.project,
            self.region,
            self.queue,
            self.worker_job,
            self.invoker_service_account,
        )


def dispatch_ingestion(
    configuration: AICloudTasksSettings, job_id: UUID, *, attempt: int
) -> None:
    client = create_cloud_tasks_client()
    try:
        enqueue_job(
            client,
            configuration.target(),
            operation_id=f"ingestion:{job_id}",
            dispatch_attempt=attempt,
        )
    finally:
        client.transport.close()


def install_ingestion_wakeup_hooks(
    factory: sessionmaker, configuration: AICloudTasksSettings
) -> None:
    """Dispatch only after the durable ingestion row commits."""
    if not configuration.enabled:
        return
    from app.modules.indexing.ingestion_models import IngestionJob

    def after_flush(session: Session, _context) -> None:
        pending = session.info.setdefault(_TRACKED_INGESTION_IDS, set())
        pending.update(
            row.id for row in session.new if isinstance(row, IngestionJob) and row.id is not None
        )

    def after_commit(session: Session) -> None:
        if session.in_nested_transaction():
            return
        job_ids = session.info.pop(_TRACKED_INGESTION_IDS, set())
        for job_id in job_ids:
            try:
                dispatch_ingestion(configuration, job_id, attempt=0)
            except (TaskDispatchError, ValueError):
                # The accepted DB row remains durable; the scheduled reconciler retries it.
                logger.warning("ai_task_dispatch_unconfirmed")

    def after_rollback(session: Session) -> None:
        session.info.pop(_TRACKED_INGESTION_IDS, None)

    event.listen(factory, "after_flush", after_flush)
    event.listen(factory, "after_commit", after_commit)
    event.listen(factory, "after_rollback", after_rollback)


def reconcile_due_ingestion(
    session: Session,
    configuration: AICloudTasksSettings,
    *,
    attempt: int,
    stale_after_seconds: int,
    limit: int = 100,
) -> tuple[int, int]:
    """Wake accepted or stale ingestion jobs without changing their durable state."""
    from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus

    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("invalid reconciliation attempt")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("invalid reconciliation limit")
    if type(stale_after_seconds) is not int or stale_after_seconds < 1:
        raise ValueError("invalid stale threshold")
    configuration.target()

    cutoff = func.now() - timedelta(seconds=stale_after_seconds)
    due = select(IngestionJob.id).where(
        or_(
            and_(
                IngestionJob.status == IngestionJobStatus.ACCEPTED,
                IngestionJob.next_action_at <= func.now(),
            ),
            and_(
                IngestionJob.status == IngestionJobStatus.PROCESSING,
                IngestionJob.heartbeat_at <= cutoff,
            ),
        )
    ).order_by(IngestionJob.next_action_at, IngestionJob.id).limit(limit)

    dispatched = unconfirmed = 0
    for job_id in session.scalars(due).all():
        try:
            dispatch_ingestion(configuration, job_id, attempt=attempt)
        except (TaskDispatchError, ValueError):
            unconfirmed += 1
            logger.warning("ai_task_dispatch_unconfirmed")
        else:
            dispatched += 1
    return dispatched, unconfirmed


__all__ = [
    "AICloudTasksSettings",
    "dispatch_cycle_id",
    "dispatch_ingestion",
    "install_ingestion_wakeup_hooks",
    "reconcile_due_ingestion",
]
