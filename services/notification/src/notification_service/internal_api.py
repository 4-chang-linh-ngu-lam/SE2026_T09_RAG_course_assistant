from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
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
EventProducer = Annotated[
    object,
    Depends(require_internal_service(callers={"core", "learning"})),
]
DB = Depends(get_db)


@router.post("/internal/v1/events", response_model=EventAccepted, status_code=202)
def accept_event(
    body: EventEnvelope,
    producer: EventProducer,
    session: Session = DB,
):
    if producer.service_id != body.source:
        raise HTTPException(403, "EVENT_SOURCE_MISMATCH")
    try:
        validate_event_contract(body)
    except ValueError:
        raise HTTPException(422, "INVALID_EVENT_CONTRACT") from None

    fingerprint = event_fingerprint(body)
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
                job_exists = session.scalar(
                    select(NotificationJob.id).where(NotificationJob.event_id == body.event_id)
                )
                if job_exists is None:
                    raise HTTPException(503, "EVENT_JOB_PERSISTENCE_INCOMPLETE")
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
        if (
            session.scalar(
                select(NotificationJob.id).where(NotificationJob.event_id == body.event_id)
            )
            is None
        ):
            raise HTTPException(503, "EVENT_JOB_PERSISTENCE_INCOMPLETE") from None
    except SQLAlchemyError:
        raise HTTPException(503, "EVENT_PERSISTENCE_UNAVAILABLE") from None
    try:
        dispatch_notification(body.event_id)
    except TaskDispatchError:
        # The committed job remains durable. The producer can retry the same
        # event identity, and bounded reconciliation must handle ambiguous sends.
        raise HTTPException(503, "EVENT_DISPATCH_UNCONFIRMED") from None
    return EventAccepted(event_id=body.event_id)
