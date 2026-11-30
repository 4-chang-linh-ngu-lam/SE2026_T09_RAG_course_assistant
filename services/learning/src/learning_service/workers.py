"""Durable AI and notification dispatch primitives; network work runs outside DB transactions."""

from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from learning_service.config import Settings, settings
from learning_service.db import transaction
from learning_service.models import AIJob, Assignment, Attempt, OutboxEvent
from learning_service.notification_client import (
    NotificationDeliveryError,
    NotificationEventRejected,
)


class EventDispatcher(Protocol):
    def __call__(
        self, event_type: str, event_id: str, payload: dict, occurred_at: datetime
    ) -> None: ...


class AiProcessingRejected(Exception):
    """A permanent AI job failure that must not be retried indefinitely."""


def dispatch_outbox_once(session: Session, dispatch: EventDispatcher, *, now=None) -> bool:
    now = now or datetime.now(UTC)
    with transaction(session):
        event = session.scalar(
            select(OutboxEvent)
            .where(
                or_(
                    and_(OutboxEvent.status == "PENDING", OutboxEvent.next_action_at <= now),
                    and_(
                        OutboxEvent.status == "PROCESSING",
                        OutboxEvent.next_action_at <= now,
                    ),
                )
            )
            .order_by(OutboxEvent.next_action_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if event is None:
            return False
        event.status = "PROCESSING"
        event.attempts += 1
        generation = event.attempts
        event.next_action_at = now + timedelta(seconds=60)
        event_id, event_type, payload, occurred_at = (
            event.event_id,
            event.event_type,
            event.payload,
            event.created_at,
        )
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=UTC)
    try:
        dispatch(event_type, str(event_id), payload, occurred_at)
    except NotificationEventRejected:
        with transaction(session):
            current = session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.event_id == event_id,
                    OutboxEvent.status == "PROCESSING",
                    OutboxEvent.attempts == generation,
                )
                .with_for_update()
            )
            if current is not None:
                current.status = "FAILED"
        return True
    except NotificationDeliveryError as error:
        with transaction(session):
            current = session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.event_id == event_id,
                    OutboxEvent.status == "PROCESSING",
                    OutboxEvent.attempts == generation,
                )
                .with_for_update()
            )
            if current is not None:
                if error.retry_after_seconds is not None:
                    delay = min(error.retry_after_seconds, 300)
                else:
                    exponent = min(max(current.attempts - 1, 0), 9)
                    delay = min(2**exponent, 300)
                current.status = "PENDING"
                current.next_action_at = now + timedelta(seconds=delay)
        return True
    with transaction(session):
        current = session.scalar(
            select(OutboxEvent)
            .where(
                OutboxEvent.event_id == event_id,
                OutboxEvent.status == "PROCESSING",
                OutboxEvent.attempts == generation,
            )
            .with_for_update()
        )
        if current is not None and current.status == "PROCESSING":
            current.status = "DELIVERED"
    return True


class AiJobWorker:
    def __init__(self, configuration: Settings = settings, *, client: httpx.Client | None = None):
        self.configuration = configuration
        self.client = client

    def execute_once(self, session: Session, *, now=None) -> bool:
        now = now or datetime.now(UTC)
        lease = uuid4()
        with transaction(session):
            job = session.scalar(
                select(AIJob)
                .where(AIJob.status == "PENDING", AIJob.next_action_at <= now)
                .order_by(AIJob.next_action_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                return False
            job.status = "PROCESSING"
            job.lease_token = lease
            job.lease_until = now + timedelta(seconds=self.configuration.worker_lease_seconds)
            job_id, job_type, payload = job.id, job.type, job.request_payload
        try:
            result = self._run(job_type, payload)
        except AiProcessingRejected as error:
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.lease_token == lease:
                    current.status = "FAILED"
                    current.error_code = str(error)[:80]
                    current.lease_token = None
                    current.lease_until = None
            return True
        except (httpx.TimeoutException, httpx.NetworkError):
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.lease_token == lease:
                    current.status = "PENDING"
                    current.lease_token = None
                    current.lease_until = None
                    current.next_action_at = now + timedelta(seconds=5)
            return True
        with transaction(session):
            current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
            if current and current.status == "PROCESSING" and current.lease_token == lease:
                current.result_payload = result
                current.status = "SUCCEEDED"
                current.lease_token = None
                current.lease_until = None
        return True

    def _run(self, job_type: str, payload: dict) -> dict:
        if self.configuration.ai_mode == "mock":
            if self.configuration.environment != "testing":
                raise RuntimeError("Mock AI is restricted to Testing")
            if job_type == "QUESTION_GENERATION":
                types = payload.get("question_types", [])
                count = payload.get("question_count", 0)
                if not types or not 1 <= count <= 50:
                    raise AiProcessingRejected("INVALID_GENERATION_REQUEST")
                generated = []
                for index in range(count):
                    kind = types[index % len(types)]
                    item = {
                        "type": kind,
                        "content": {
                            "prompt": f"Testing mock question {index + 1}",
                            "explanation": "Testing mock explanation",
                        },
                        "source_refs": [],
                    }
                    if kind == "SHORT_ESSAY":
                        item["rubric"] = {"criteria": []}
                    elif kind == "TRUE_FALSE":
                        item["content"]["statements"] = [{"id": "statement-1", "text": "Testing mock statement"}]
                        item["answer_key"] = {"value": {"statement-1": True}}
                    else:
                        item["content"]["options"] = [{"id": "A", "text": "Testing mock A"}, {"id": "B", "text": "Testing mock B"}]
                        item["answer_key"] = {"value": "A"} if kind == "SINGLE_CHOICE" else {"selected_options": ["A"]}
                    generated.append(item)
                return {"questions": generated, "review_required": True}
            if job_type == "ESSAY_GRADING":
                return {
                    "suggestions": [
                        {"item_id": item_id, "score": "0", "feedback": "Testing mock suggestion"}
                        for item_id in payload.get("essay_item_ids", [])
                    ],
                    "teacher_confirmation_required": True,
                }
            raise AiProcessingRejected("UNSUPPORTED_JOB_TYPE")
        if self.configuration.ai_mode != "http" or not self.configuration.ai_api_url:
            raise AiProcessingRejected("AI_DISABLED")
        # The remote AI durable-job contract is deliberately isolated here; Learning owns persistence.
        raise AiProcessingRejected("AI_HTTP_CONTRACT_UNCONFIGURED")


def recover_expired_leases(session: Session, *, now=None) -> int:
    now = now or datetime.now(UTC)
    with transaction(session):
        rows = session.scalars(
            select(AIJob)
            .where(AIJob.status == "PROCESSING", AIJob.lease_until <= now)
            .with_for_update(skip_locked=True)
        ).all()
        for job in rows:
            job.status = "PENDING"
            job.lease_token = None
            job.lease_until = None
            job.next_action_at = now
    return len(rows)


def submit_expired_attempts_once(session: Session, *, now=None) -> bool:
    now = now or datetime.now(UTC)
    with transaction(session):
        attempt = session.scalar(
            select(Attempt)
            .where(
                Attempt.status == "IN_PROGRESS",
                Attempt.expires_at.is_not(None),
                Attempt.expires_at <= now,
            )
            .order_by(Attempt.expires_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if attempt is None:
            return False
        from learning_service.api import _autograde

        attempt.status = "SUBMITTED"
        attempt.submitted_at = attempt.expires_at
        _autograde(session, attempt, attempt.submitted_at)
        assignment = (
            session.get(Assignment, attempt.assignment_id) if attempt.assignment_id else None
        )
        session.add(
            OutboxEvent(
                event_id=uuid4(),
                event_type="learning.submission_received",
                payload={
                    "attempt_id": str(attempt.id),
                    "classroom_id": str(assignment.classroom_id) if assignment else None,
                },
            )
        )
    return True
