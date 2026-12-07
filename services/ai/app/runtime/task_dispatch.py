"""Opt-in Cloud Tasks wake-ups for AI's durable background queues."""

import logging
from datetime import timedelta
from uuid import UUID

from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    create_cloud_tasks_client,
    enqueue_job,
)
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import and_, event, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)
_TRACKED_KEY = "lumi_ai_pending_wakeups"


def _dispatch_failure_event(error: TaskDispatchError) -> str:
    cause = error.__cause__
    if cause is None:
        return "ai_task_dispatch_unconfirmed"
    code = getattr(cause, "code", None)
    try:
        code = code() if callable(code) else code
        code = getattr(code, "value", code)
    except (AttributeError, TypeError, ValueError):
        code = None
    if code == 403 or type(cause).__name__ == "PermissionDenied":
        return "ai_task_dispatch_permission_denied"
    if code == 409 or type(cause).__name__ == "AlreadyExists":
        return "ai_task_dispatch_conflict"
    if code == 429 or type(cause).__name__ == "ResourceExhausted":
        return "ai_task_dispatch_rate_limited"
    if isinstance(code, int) and 500 <= code <= 599:
        return "ai_task_dispatch_provider_unavailable"
    return "ai_task_dispatch_unconfirmed"


class AICloudTasksSettings(BaseSettings):
    enabled: bool = False
    project: str = ""
    region: str = ""
    queue: str = ""
    worker_job: str = ""
    invoker_service_account: str = ""
    model_config = SettingsConfigDict(env_prefix="AI_CLOUD_TASKS_", env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def validate_target(self):
        if self.enabled:
            self.target()
        return self

    def target(self) -> JobTarget:
        return JobTarget(self.project, self.region, self.queue, self.worker_job, self.invoker_service_account)


def dispatch_ai(configuration: AICloudTasksSettings, kind: str, row_id: UUID, *, attempt: int = 0) -> None:
    if kind not in {"ingestion", "learning", "recovery"}:
        raise ValueError("invalid AI durable job kind")
    client = create_cloud_tasks_client()
    try:
        enqueue_job(client, configuration.target(), operation_id=f"{kind}:{row_id}", dispatch_attempt=attempt)
    finally:
        client.transport.close()


def install_ai_wakeup_hooks(factory: sessionmaker, configuration: AICloudTasksSettings) -> None:
    """Attach post-commit wake-ups to this AI session factory only.

    These are best effort; the durable row must be reconciled separately after
    a crash, uncertain enqueue, retry delay, or when the service was paused.
    """
    if not configuration.enabled:
        return
    from app.modules.indexing.ingestion_models import IngestionJob
    from app.modules.indexing.recovery_models import IndexRecoveryJob
    from app.modules.learning_jobs.models import LearningAIJob

    def after_flush(session, _context):
        pending = session.info.setdefault(_TRACKED_KEY, set())
        for row in session.new:
            if isinstance(row, IngestionJob) and row.id is not None:
                pending.add(("ingestion", row.id))
            elif isinstance(row, LearningAIJob) and row.id is not None:
                pending.add(("learning", row.id))
            elif isinstance(row, IndexRecoveryJob) and row.id is not None:
                pending.add(("recovery", row.id))

    def after_commit(session):
        if session.in_nested_transaction():
            return
        for kind, row_id in session.info.pop(_TRACKED_KEY, set()):
            try:
                dispatch_ai(configuration, kind, row_id)
            except TaskDispatchError as error:
                logger.warning(_dispatch_failure_event(error))
            except ValueError:
                logger.warning("ai_task_dispatch_invalid_target")

    def after_rollback(session):
        session.info.pop(_TRACKED_KEY, None)

    event.listen(factory, "after_flush", after_flush)
    event.listen(factory, "after_commit", after_commit)
    event.listen(factory, "after_rollback", after_rollback)


def reconcile_due_ai(
    session: Session, configuration: AICloudTasksSettings, *, attempt: int,
    stale_after_seconds: int, limit: int = 100,
) -> tuple[int, int]:
    from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus
    from app.modules.indexing.recovery_models import IndexRecoveryJob, IndexRecoveryStatus
    from app.modules.learning_jobs.models import LearningAIJob, LearningAIJobStatus

    if not configuration.enabled:
        raise RuntimeError("AI Cloud Tasks dispatch is disabled")
    if type(attempt) is not int or not 1 <= attempt <= 1_000_000:
        raise ValueError("invalid reconciliation attempt")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("invalid reconciliation limit")
    if type(stale_after_seconds) is not int or stale_after_seconds < 1:
        raise ValueError("invalid stale threshold")
    cutoff = func.now() - timedelta(seconds=stale_after_seconds)
    queries = (
        ("ingestion", select(IngestionJob.id).where(or_(
            and_(IngestionJob.status == IngestionJobStatus.ACCEPTED, IngestionJob.next_action_at <= func.now()),
            and_(IngestionJob.status == IngestionJobStatus.PROCESSING, IngestionJob.heartbeat_at <= cutoff),
        )).order_by(IngestionJob.next_action_at, IngestionJob.id)),
        ("learning", select(LearningAIJob.id).where(or_(
            and_(LearningAIJob.status == LearningAIJobStatus.ACCEPTED, LearningAIJob.next_action_at <= func.now()),
            and_(LearningAIJob.status == LearningAIJobStatus.PROCESSING, LearningAIJob.heartbeat_at <= cutoff),
        )).order_by(LearningAIJob.next_action_at, LearningAIJob.id)),
        ("recovery", select(IndexRecoveryJob.id).where(or_(
            and_(IndexRecoveryJob.status.in_([IndexRecoveryStatus.ACCEPTED, IndexRecoveryStatus.WAITING_DOCUMENT]), IndexRecoveryJob.next_action_at <= func.now()),
            and_(IndexRecoveryJob.status == IndexRecoveryStatus.PROCESSING, IndexRecoveryJob.lease_until <= cutoff),
        )).order_by(IndexRecoveryJob.next_action_at, IndexRecoveryJob.id)),
    )
    sent = failed = total = 0
    for kind, query in queries:
        if total >= limit:
            break
        for row_id in session.scalars(query.limit(limit - total)).all():
            total += 1
            try:
                dispatch_ai(configuration, kind, row_id, attempt=attempt)
            except TaskDispatchError as error:
                logger.warning(_dispatch_failure_event(error))
                failed += 1
            else:
                sent += 1
    return sent, failed
