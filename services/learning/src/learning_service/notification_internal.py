from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from learning_service.db import get_db
from learning_service.internal_auth import require_service_jwt
from learning_service.models import Assignment, Attempt

router = APIRouter()
Service = Annotated[
    object,
    Depends(
        require_service_jwt(scopes={"learning:notifications:resolve"}, callers={"notification"})
    ),
]
DB = Annotated[Session, Depends(get_db)]


class LearningNotificationResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: str
    event_version: int
    payload: dict


class LearningNotificationResolutionResponse(BaseModel):
    resolved: Literal[True] = True
    classroom_id: UUID
    recipient_kind: Literal["STUDENTS", "LECTURERS", "USERS"]
    user_ids: list[UUID] = Field(default_factory=list)
    exclude_user_ids: list[UUID] = Field(default_factory=list)
    resource_type: str | None = None
    resource_id: UUID | None = None


@router.post(
    "/internal/v1/notifications/resolve-event",
    response_model=LearningNotificationResolutionResponse,
)
def resolve_notification_event(
    body: LearningNotificationResolutionRequest,
    _caller: Service,
    session: DB,
):
    if body.event_version != 1:
        raise HTTPException(422, "UNSUPPORTED_EVENT_VERSION")
    if body.event_type in {"learning.assignment_published", "learning.assignment_due_soon"}:
        assignment_id = _uuid(body.payload.get("assignment_id"))
        classroom_id = _uuid(body.payload.get("classroom_id"))
        assignment = session.get(Assignment, assignment_id) if assignment_id else None
        if (
            assignment is None
            or classroom_id is None
            or assignment.classroom_id != classroom_id
            or assignment.status not in {"PUBLISHED", "CLOSED"}
        ):
            raise HTTPException(404, "ASSIGNMENT_NOT_FOUND")
        completed = []
        if body.event_type == "learning.assignment_due_soon":
            completed = list(
                session.scalars(
                    select(Attempt.user_id).where(
                        Attempt.assignment_id == assignment.id,
                        Attempt.status.in_({"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}),
                    )
                )
            )
        return LearningNotificationResolutionResponse(
            classroom_id=assignment.classroom_id,
            recipient_kind="STUDENTS",
            exclude_user_ids=completed,
            resource_type="assignment",
            resource_id=assignment.id,
        )

    if body.event_type in {
        "learning.submission_received",
        "learning.grade_published",
        "learning.grade_updated",
    }:
        attempt_id = _uuid(body.payload.get("attempt_id"))
        attempt = session.get(Attempt, attempt_id) if attempt_id else None
        if attempt is None or attempt.assignment_id is None:
            raise HTTPException(404, "ATTEMPT_NOT_FOUND")
        assignment = session.get(Assignment, attempt.assignment_id)
        if assignment is None:
            raise HTTPException(404, "ASSIGNMENT_NOT_FOUND")
        if body.event_type == "learning.submission_received":
            if attempt.status not in {"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}:
                raise HTTPException(409, "SUBMISSION_NOT_READY")
            recipient_kind, user_ids = "LECTURERS", []
        else:
            if attempt.status != "PUBLISHED":
                raise HTTPException(409, "GRADE_NOT_PUBLISHED")
            recipient_kind, user_ids = "USERS", [attempt.user_id]
        return LearningNotificationResolutionResponse(
            classroom_id=assignment.classroom_id,
            recipient_kind=recipient_kind,
            user_ids=user_ids,
            resource_type="assignment",
            resource_id=assignment.id,
        )
    raise HTTPException(422, "UNSUPPORTED_NOTIFICATION_EVENT")


def _uuid(value) -> UUID | None:
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, TypeError):
        return None
