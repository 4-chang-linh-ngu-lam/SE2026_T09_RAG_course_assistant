import json
from datetime import datetime
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

CORE_EVENT_TYPES = frozenset(
    {
        "CLASS_ENROLLMENT_CHANGED",
        "CLASS_ENROLLMENT_MODE_CHANGED",
        "CLASS_TEACHERS_CHANGED",
        "CLASS_STATUS_CHANGED",
        "CLASS_STUDENT_TRANSFERRED",
        "HOMEROOM_STUDENT_TRANSFERRED",
        "SOCIAL_POST_CREATED",
        "SOCIAL_COMMENT_CREATED",
        "CALENDAR_DEADLINE_CHANGED",
    }
)
LEARNING_EVENT_TYPES = frozenset(
    {
        "learning.assignment_published",
        "learning.assignment_due_soon",
        "learning.submission_received",
        "learning.grade_published",
        "learning.grade_updated",
    }
)
ALL_EVENT_TYPES = CORE_EVENT_TYPES | LEARNING_EVENT_TYPES


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    event_type: str = Field(min_length=1, max_length=100)
    event_version: int = Field(gt=0)
    source: Literal["core", "learning"]
    occurred_at: AwareDatetime
    request_id: UUID
    payload: dict[str, Any]


class EventAccepted(BaseModel):
    event_id: UUID
    accepted: Literal[True] = True


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_type: str
    title: str
    body: str
    resource_type: str | None
    resource_id: UUID | None
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationResponse]
    unread_count: int
    next_cursor: str | None


class PreferenceInput(BaseModel):
    event_type: str = Field(min_length=1, max_length=100)
    enabled: bool


class PreferenceResponse(BaseModel):
    event_type: str
    enabled: bool


class PreferenceList(BaseModel):
    items: list[PreferenceResponse]


class CoreEventResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: str
    event_version: int
    occurred_at: AwareDatetime
    payload: dict[str, Any]


class CoreEventResolutionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolved: Literal[True] = True
    recipient_ids: list[UUID]
    safe_payload: dict[str, Any]


class CoreRecipientResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classroom_id: UUID
    recipient_kind: Literal["STUDENTS", "LECTURERS", "USERS"]
    user_ids: list[UUID] = Field(default_factory=list, max_length=500)
    exclude_user_ids: list[UUID] = Field(default_factory=list, max_length=500)


class CoreRecipientResolutionResponse(BaseModel):
    resolved: Literal[True] = True
    recipient_ids: list[UUID]


class LearningResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: str
    event_version: int
    payload: dict[str, Any]


class LearningResolutionResponse(BaseModel):
    resolved: Literal[True] = True
    classroom_id: UUID
    recipient_kind: Literal["STUDENTS", "LECTURERS", "USERS"]
    user_ids: list[UUID] = Field(default_factory=list)
    exclude_user_ids: list[UUID] = Field(default_factory=list)
    resource_type: str | None = None
    resource_id: UUID | None = None


class _CoreClassEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    class_id: UUID
    school_id: UUID | None = None
    recipient_ids: list[UUID] | None = None


class _ClassChanged(_CoreClassEvent):
    version: int = Field(ge=1)
    status: Literal["ACTIVE", "ARCHIVED"] | None = None


class _StudentTransferred(_CoreClassEvent):
    destination_class_id: UUID
    student_id: UUID
    effective_at: AwareDatetime
    version: int | None = Field(default=None, ge=1)


class _HomeroomTransferred(_CoreClassEvent):
    destination_homeroom_id: UUID
    student_id: UUID
    effective_at: AwareDatetime


class _PostCreated(_CoreClassEvent):
    post_id: UUID
    author_id: UUID


class _CommentCreated(_PostCreated):
    comment_id: UUID
    post_author_id: UUID


class _DeadlineChanged(_CoreClassEvent):
    event_id: UUID
    external_ref: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=1)


class _LearningEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classroom_id: UUID


class _AssignmentEvent(_LearningEvent):
    assignment_id: UUID


class _AttemptEvent(_LearningEvent):
    attempt_id: UUID


_CORE_SCHEMAS = {
    "CLASS_ENROLLMENT_CHANGED": _ClassChanged,
    "CLASS_ENROLLMENT_MODE_CHANGED": _ClassChanged,
    "CLASS_TEACHERS_CHANGED": _ClassChanged,
    "CLASS_STATUS_CHANGED": _ClassChanged,
    "CLASS_STUDENT_TRANSFERRED": _StudentTransferred,
    "HOMEROOM_STUDENT_TRANSFERRED": _HomeroomTransferred,
    "SOCIAL_POST_CREATED": _PostCreated,
    "SOCIAL_COMMENT_CREATED": _CommentCreated,
    "CALENDAR_DEADLINE_CHANGED": _DeadlineChanged,
}
_LEARNING_SCHEMAS = {
    "learning.assignment_published": _AssignmentEvent,
    "learning.assignment_due_soon": _AssignmentEvent,
    "learning.submission_received": _AttemptEvent,
    "learning.grade_published": _AttemptEvent,
    "learning.grade_updated": _AttemptEvent,
}


def validate_event_contract(event: EventEnvelope) -> EventEnvelope:
    schemas, expected_version = (
        (_CORE_SCHEMAS, 2) if event.source == "core" else (_LEARNING_SCHEMAS, 1)
    )
    schema = schemas.get(event.event_type)
    if schema is None or event.event_version != expected_version:
        raise ValueError("Unsupported event type or version")
    schema.model_validate(event.payload)
    return event


def event_fingerprint(event: EventEnvelope) -> str:
    stable = {
        "event_type": event.event_type,
        "event_version": event.event_version,
        "source": event.source,
        "payload": event.payload,
    }
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(canonical.encode("utf-8")).hexdigest()
