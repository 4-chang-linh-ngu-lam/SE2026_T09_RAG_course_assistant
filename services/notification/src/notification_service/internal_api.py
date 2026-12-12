import logging
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from lumi_service_auth.cloud_tasks import TaskDispatchError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from notification_service.contracts import (
    EventAccepted,
    EventEnvelope,
    event_fingerprint,
    validate_event_contract,
)
from notification_service.db import get_db, transaction
from notification_service.internal_auth import require_internal_service
from notification_service.models import EventInbox, NotificationJob
from notification_service.task_dispatch import dispatch_notification

router = APIRouter()
_LOGGER = logging.getLogger(__name__)
_SAFE_PROVIDER_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
EventProducer = Annotated[
    object,
    Depends(require_internal_service(callers={"core", "learning"})),
]
DB = Depends(get_db)


def _dispatch_failure_fields(error: TaskDispatchError) -> tuple[str, str | None]:
    cause = error.__cause__
    while isinstance(cause, TaskDispatchError) and cause.__cause__ is not None:
        cause = cause.__cause__
    source = cause or error
    raw_code = getattr(source, "code", None)
    if callable(raw_code):
        try:
            raw_code = raw_code()
        except (RuntimeError, TypeError, ValueError):
            raw_code = None
    provider_code = getattr(raw_code, "name", None) or raw_code
    if isinstance(provider_code, int):
        provider_code = str(provider_code)
    if not isinstance(provider_code, str) or not _SAFE_PROVIDER_CODE.fullmatch(provider_code):
        provider_code = None
    return type(source).__name__, provider_code


@router.post("/internal/v1/events", response_model=EventAccepted, status_code=202)
def accept_event(
    body: EventEnvelope,
    producer: EventProducer,
    session: Session = DB,
    trace_header: Annotated[str | None, Header(alias="X-Cloud-Trace-Context")] = None,
):
    if producer.service_id != body.source:
        raise HTTPException(403, "EVENT_SOURCE_MISMATCH")
    try:
        validate_event_contract(body)
    except ValueError:
        raise HTTPException(422, "INVALID_EVENT_CONTRACT") from None

    fingerprint = event_fingerprint(body)
    should_dispatch = True

    def _needs_dispatch(job: NotificationJob) -> bool:
        if job.status in {"COMPLETED", "FAILED"}:
            return False
        if job.status == "PROCESSING" and job.lease_until is not None:
            lease_until = (
                job.lease_until
                if job.lease_until.tzinfo is not None
                else job.lease_until.replace(tzinfo=UTC)
            )
            if lease_until > datetime.now(UTC):
                return False
        return True

    try:
        with transaction(session):
            existing = session.scalar(
                select(EventInbox).where(EventInbox.id == body.event_id).with_for_update()
            )
            if existing is not None:
                if (
                    existing.source != body.source
                    or existing.event_type != body.event_type
                    or existing.event_version != body.event_version
                    or existing.payload_fingerprint != fingerprint
                ):
                    raise HTTPException(409, "EVENT_ID_PAYLOAD_CONFLICT")
                job = session.scalar(
                    select(NotificationJob).where(NotificationJob.event_id == body.event_id)
                )
                if job is None:
                    raise HTTPException(503, "EVENT_JOB_PERSISTENCE_INCOMPLETE")
                should_dispatch = _needs_dispatch(job)
            else:
                inbox = EventInbox(
                    id=body.event_id,
                    source=body.source,
                    event_type=body.event_type,
                    event_version=body.event_version,
                    occurred_at=body.occurred_at,
                    request_id=body.request_id,
                    payload=body.payload,
                    payload_fingerprint=fingerprint,
                    status="RECEIVED",
                )
                session.add(inbox)
                session.flush()
                session.add(NotificationJob(event_id=body.event_id, status="PENDING", attempt_count=0))
                session.flush()
    except IntegrityError:
        session.rollback()
        existing = session.get(EventInbox, body.event_id)
        if existing is None:
            raise HTTPException(503, "EVENT_PERSISTENCE_UNAVAILABLE") from None
        if (
            existing.source != body.source
            or existing.event_type != body.event_type
            or existing.event_version != body.event_version
            or existing.payload_fingerprint != fingerprint
        ):
            raise HTTPException(409, "EVENT_ID_PAYLOAD_CONFLICT") from None
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == body.event_id)
        )
        if job is None:
            raise HTTPException(503, "EVENT_JOB_PERSISTENCE_INCOMPLETE") from None
        should_dispatch = _needs_dispatch(job)
    except SQLAlchemyError:
        raise HTTPException(503, "EVENT_PERSISTENCE_UNAVAILABLE") from None
    if not should_dispatch:
        return EventAccepted(event_id=body.event_id)
    try:
        dispatch_notification(body.event_id)
    except TaskDispatchError as error:
        # The committed job remains durable. The producer can retry the same
        # event identity, and bounded reconciliation must handle ambiguous sends.
        trace_match = re.fullmatch(
            r"([0-9a-fA-F]{32})(?:/[0-9]+(?:;o=[01])?)?", trace_header or ""
        )
        cause_type, provider_code = _dispatch_failure_fields(error)
        _LOGGER.error(
            "Notification event dispatch unconfirmed event_id=%s request_id=%s "
            "trace_id=%s cause_type=%s provider_code=%s",
            body.event_id,
            body.request_id,
            trace_match.group(1).lower() if trace_match else "unavailable",
            cause_type,
            provider_code or "unavailable",
        )
        raise HTTPException(503, "EVENT_DISPATCH_UNCONFIRMED") from None
    return EventAccepted(event_id=body.event_id)
