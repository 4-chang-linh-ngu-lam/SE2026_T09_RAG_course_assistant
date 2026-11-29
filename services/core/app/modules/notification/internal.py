from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.auth_dependencies import require_service_scopes
from app.common.db import get_db
from app.common.errors import AppError
from app.common.outbox import OUTBOX_SCHEMA_VERSION, OutboxEvent
from app.modules.classroom.public import get_notification_audience
from app.modules.classroom.repository import ClassroomRepository
from app.modules.identity.public import get_users_summaries
from app.modules.notification.events import InvalidEvent, prepare_delivery
from app.modules.notification.schemas import (
    CoreEventResolutionRequest,
    CoreEventResolutionResponse,
    CoreRecipientResolutionRequest,
    CoreRecipientResolutionResponse,
)

router = APIRouter()
NOTIFICATION_RESOLUTION_SCOPE = "core:notifications:resolve"
Service = Annotated[
    object, Depends(require_service_scopes(NOTIFICATION_RESOLUTION_SCOPE, audience="core"))
]
SessionDep = Annotated[Session, Depends(get_db)]


@router.post(
    "/internal/v1/notifications/resolve-core-event", response_model=CoreEventResolutionResponse
)
def resolve_core_event(body: CoreEventResolutionRequest, caller: Service, session: SessionDep):
    if caller.service_id != "notification":
        raise AppError(403)
    if body.event_version != OUTBOX_SCHEMA_VERSION:
        raise AppError(422, "Unsupported notification event version")
    payload = body.payload
    aggregate_id = (
        payload.get("comment_id")
        or payload.get("post_id")
        or payload.get("event_id")
        or payload.get("class_id")
    )
    if aggregate_id is None:
        raise AppError(422, "Notification event is missing its aggregate identity")
    event = OutboxEvent(
        id=body.event_id,
        event_type=body.event_type,
        aggregate_id=str(aggregate_id),
        payload_json=payload,
        schema_version=body.event_version,
        aggregate_version=payload.get("version"),
    )
    try:
        recipient_ids, safe_payload = prepare_delivery(session, event)
    except InvalidEvent:
        raise AppError(422, "Notification event cannot be resolved") from None
    return CoreEventResolutionResponse(recipient_ids=recipient_ids, safe_payload=safe_payload)


@router.post(
    "/internal/v1/notifications/resolve-recipients", response_model=CoreRecipientResolutionResponse
)
def resolve_recipients(body: CoreRecipientResolutionRequest, caller: Service, session: SessionDep):
    if caller.service_id != "notification":
        raise AppError(403)
    audience = get_notification_audience(body.classroom_id, session=session)
    if audience is None:
        raise AppError(404, "Classroom recipient scope is unavailable")
    repository = ClassroomRepository(session)
    if body.recipient_kind == "STUDENTS":
        candidates = {row.student_id for row in repository.active_memberships(body.classroom_id)}
    elif body.recipient_kind == "LECTURERS":
        candidates = {row.lecturer_id for row in repository.active_teachers(body.classroom_id)}
    else:
        candidates = set(body.user_ids)
    candidates -= set(body.exclude_user_ids)
    users = get_users_summaries(sorted(candidates), session=session)
    recipients = sorted(
        user_id
        for user_id in candidates
        if (user := users.get(user_id)) is not None
        and user.status == "ACTIVE"
        and user.school_id == audience.school_id
    )
    return CoreRecipientResolutionResponse(recipient_ids=recipients)
