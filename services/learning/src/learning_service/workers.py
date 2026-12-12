"""Durable AI and notification dispatch primitives; network work runs outside DB transactions."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from learning_service.ai_client import (
    AIClientError,
    AIClientUnavailable,
    AIJobKind,
    AIJobPoll,
    AIJobState,
    AIProtocolError,
    AIRequestRejected,
    LearningAIClient,
)
from learning_service.config import Settings, settings
from learning_service.db import transaction
from learning_service.document_source_client import (
    DocumentSourceReference,
    DocumentSourceRejected,
    DocumentSourceUnavailable,
    LearningDocumentSourceClient,
)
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
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.Client | None = None,
        ai_client: LearningAIClient | None = None,
        document_client: LearningDocumentSourceClient | None = None,
    ):
        self.configuration = configuration
        self.client = client
        self.ai_client = ai_client or (
            LearningAIClient(configuration, client=client)
            if configuration.ai_mode == "http"
            else None
        )
        self.document_client = document_client or (
            LearningDocumentSourceClient(configuration)
            if configuration.document_api_url
            else None
        )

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
            job_id, job_type, payload, remote_job_id = (
                job.id,
                job.type,
                job.request_payload,
                job.ai_job_id,
            )
        try:
            self._validate_requested_sources(job_id, payload)
            result = self._run(job_type, payload, job_id=job_id, remote_job_id=remote_job_id)
        except AiProcessingRejected as error:
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.lease_token == lease:
                    current.status = "FAILED"
                    current.error_code = str(error)[:80]
                    current.lease_token = None
                    current.lease_until = None
            return True
        except (AIClientUnavailable, httpx.TimeoutException, httpx.NetworkError) as error:
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.lease_token == lease:
                    current.status = "PENDING"
                    current.lease_token = None
                    current.lease_until = None
                    delay = (
                        error.retry_after_seconds
                        if isinstance(error, AIClientUnavailable)
                        else None
                    )
                    current.next_action_at = now + timedelta(
                        seconds=delay or max(1, int(self.configuration.worker_poll_seconds))
                    )
            return True
        except AIClientError as error:
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.lease_token == lease:
                    current.status = "FAILED"
                    current.error_code = self._safe_ai_error_code(error)
                    current.lease_token = None
                    current.lease_until = None
            return True
        if isinstance(result, AIJobPoll):
            result_payload = None
            if result.status == AIJobState.SUCCEEDED:
                try:
                    result_payload = self._validated_result(
                        job_type, payload, result.result or {}
                    )
                    self._validate_generated_sources(job_id, payload, result_payload)
                except AiProcessingRejected as error:
                    with transaction(session):
                        current = session.scalar(
                            select(AIJob).where(AIJob.id == job_id).with_for_update()
                        )
                        if current and current.status == "PROCESSING" and current.lease_token == lease:
                            current.status = "FAILED"
                            current.error_code = str(error)[:80]
                            current.lease_token = None
                            current.lease_until = None
                    return True
                except AIClientUnavailable as error:
                    with transaction(session):
                        current = session.scalar(
                            select(AIJob).where(AIJob.id == job_id).with_for_update()
                        )
                        if current and current.status == "PROCESSING" and current.lease_token == lease:
                            current.status = "PENDING"
                            current.ai_job_id = result.remote_job_id
                            current.lease_token = None
                            current.lease_until = None
                            current.next_action_at = now + timedelta(
                                seconds=error.retry_after_seconds
                                or max(1, int(self.configuration.worker_poll_seconds))
                            )
                    return True
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.status == "PROCESSING" and current.lease_token == lease:
                    current.ai_job_id = result.remote_job_id
                    current.lease_token = None
                    current.lease_until = None
                    if result.status in {AIJobState.ACCEPTED, AIJobState.PROCESSING}:
                        current.status = "PENDING"
                        delay = result.retry_after_seconds or max(
                            1, int(self.configuration.worker_poll_seconds)
                        )
                        current.next_action_at = now + timedelta(seconds=delay)
                    elif result.status == AIJobState.FAILED:
                        current.status = "FAILED"
                        current.error_code = result.error_code or "AI_JOB_FAILED"
                    else:
                        current.result_payload = result_payload
                        current.status = "SUCCEEDED"
            return True
        try:
            result = self._validated_result(job_type, payload, result)
            self._validate_generated_sources(job_id, payload, result)
        except AiProcessingRejected as error:
            with transaction(session):
                current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
                if current and current.status == "PROCESSING" and current.lease_token == lease:
                    current.status = "FAILED"
                    current.error_code = str(error)[:80]
                    current.lease_token = None
                    current.lease_until = None
            return True
        with transaction(session):
            current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
            if current and current.status == "PROCESSING" and current.lease_token == lease:
                current.result_payload = result
                current.status = "SUCCEEDED"
                current.lease_token = None
                current.lease_until = None
        return True

    def _run(
        self,
        job_type: str,
        payload: dict,
        *,
        job_id: UUID | None = None,
        remote_job_id: str | None = None,
    ) -> dict | AIJobPoll:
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
                        "source_refs": list(payload.get("document_sources", []))[:1],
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
        if self.ai_client is None or job_id is None:
            raise AIClientUnavailable("Learning AI HTTP client is not configured")
        try:
            kind = AIJobKind(job_type)
        except ValueError:
            raise AiProcessingRejected("UNSUPPORTED_JOB_TYPE") from None
        return self.ai_client.submit_or_poll(
            local_job_id=job_id,
            kind=kind,
            payload=payload,
            remote_job_id=remote_job_id,
            correlation_id=uuid5(NAMESPACE_URL, f"learning-ai-job:{job_id}"),
        )

    @staticmethod
    def _parse_source_references(values: list[dict]) -> list[DocumentSourceReference]:
        try:
            return [
                DocumentSourceReference.model_validate(
                    {
                        "document_id": item["document_id"],
                        "version_id": item["version_id"],
                        "index_ref": item["index_ref"],
                    }
                )
                for item in values
            ]
        except (KeyError, TypeError, ValueError):
            raise AiProcessingRejected("AI_SOURCE_REFERENCE_INVALID") from None

    def _verify_document_references(self, job_id: UUID, payload: dict, values: list[dict]) -> None:
        if not values:
            return
        if self.document_client is None:
            raise AIClientUnavailable("Learning Document source client is not configured")
        try:
            valid = asyncio.run(
                self.document_client.validate_references(
                    UUID(payload["classroom_id"]),
                    self._parse_source_references(values),
                    uuid5(NAMESPACE_URL, f"learning-ai-source:{job_id}"),
                )
            )
        except DocumentSourceRejected:
            raise AiProcessingRejected("DOCUMENT_SOURCE_REVOKED") from None
        except DocumentSourceUnavailable:
            raise AIClientUnavailable("Document source state could not be verified") from None
        if not valid:
            raise AiProcessingRejected("DOCUMENT_SOURCE_REVOKED")

    def _validate_requested_sources(self, job_id: UUID, payload: dict) -> None:
        if "document_sources" in payload:
            self._verify_document_references(
                job_id, payload, payload.get("document_sources") or []
            )

    def _validate_generated_sources(self, job_id: UUID, payload: dict, result: dict) -> None:
        if "document_sources" not in payload:
            return
        requested = self._parse_source_references(payload.get("document_sources") or [])
        requested_by_version = {reference.version_id: reference for reference in requested}
        generated: dict[UUID, DocumentSourceReference] = {}
        for item in result.get("questions", []):
            if not isinstance(item, dict):
                raise AiProcessingRejected("AI_RESULT_INVALID")
            source_refs = item.get("source_refs") or []
            if not isinstance(source_refs, list):
                raise AiProcessingRejected("AI_SOURCE_REFERENCE_INVALID")
            if requested and not source_refs:
                raise AiProcessingRejected("AI_SOURCE_REFERENCE_MISSING")
            references = self._parse_source_references(source_refs)
            for reference in references:
                if requested_by_version.get(reference.version_id) != reference:
                    raise AiProcessingRejected("AI_SOURCE_SCOPE_MISMATCH")
                generated[reference.version_id] = reference
        self._verify_document_references(
            job_id, payload, [item.model_dump(mode="json") for item in generated.values()]
        )

    @staticmethod
    def _validated_result(job_type: str, payload: dict, result: dict) -> dict:
        if job_type == "QUESTION_GENERATION":
            questions = result.get("questions")
            if (
                not isinstance(questions, list)
                or not questions
                or not all(isinstance(item, dict) for item in questions)
                or result.get("review_required") is not True
            ):
                raise AiProcessingRejected("AI_RESULT_INVALID")
            return result
        if job_type == "ESSAY_GRADING":
            suggestions = result.get("suggestions")
            if (
                not isinstance(suggestions, list)
                or result.get("teacher_confirmation_required") is not True
            ):
                raise AiProcessingRejected("AI_RESULT_INVALID")
            essay_ids = set(payload.get("essay_item_ids", []))
            if any(
                not isinstance(item, dict)
                or item.get("item_id") not in essay_ids
                or not isinstance(item.get("score"), str)
                or not isinstance(item.get("feedback"), str)
                for item in suggestions
            ):
                raise AiProcessingRejected("AI_RESULT_INVALID")
            return result
        raise AiProcessingRejected("UNSUPPORTED_JOB_TYPE")

    @staticmethod
    def _safe_ai_error_code(error: Exception) -> str:
        if isinstance(error, AIProtocolError):
            return "AI_PROTOCOL_ERROR"
        if isinstance(error, AIRequestRejected):
            return "AI_REQUEST_REJECTED"
        return "AI_DEPENDENCY_REJECTED"

    def close(self) -> None:
        if self.ai_client is not None:
            self.ai_client.close()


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
