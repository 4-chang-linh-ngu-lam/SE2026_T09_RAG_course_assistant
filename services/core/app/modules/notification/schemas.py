from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

LearningEventType = Literal[
    "ASSESSMENT_RESULT_RELEASED",
    "ASSIGNMENT_GRADED",
    "GRADE_PROPOSAL_PENDING",
    "GRADE_REVISION_APPROVED",
    "APPEAL_CREATED",
    "APPEAL_RESOLVED",
    "ASSESSMENT_APPROVAL_PENDING",
    "ASSESSMENT_APPROVAL_REJECTED",
    "PRACTICE_PUBLISHED",
    "ASSIGNMENT_DEADLINE_EXTENDED",
]
LearningResourceType = Literal[
    "assessment_attempt",
    "assignment_submission",
    "grade_revision",
    "appeal",
    "assessment",
    "activity",
]
LEARNING_RESOURCE_BY_EVENT = {
    "ASSESSMENT_RESULT_RELEASED": "assessment_attempt",
    "ASSIGNMENT_GRADED": "assignment_submission",
    "GRADE_PROPOSAL_PENDING": "grade_revision",
    "GRADE_REVISION_APPROVED": "grade_revision",
    "APPEAL_CREATED": "appeal",
    "APPEAL_RESOLVED": "appeal",
    "ASSESSMENT_APPROVAL_PENDING": "assessment",
    "ASSESSMENT_APPROVAL_REJECTED": "assessment",
    "PRACTICE_PUBLISHED": "activity",
    "ASSIGNMENT_DEADLINE_EXTENDED": "activity",
}
LEARNING_STUDENT_EVENTS = frozenset(
    {
        "ASSESSMENT_RESULT_RELEASED",
        "ASSIGNMENT_GRADED",
        "GRADE_REVISION_APPROVED",
        "APPEAL_RESOLVED",
        "ASSIGNMENT_DEADLINE_EXTENDED",
    }
)
LEARNING_TEACHER_EVENTS = frozenset(
    {
        "GRADE_PROPOSAL_PENDING",
        "APPEAL_CREATED",
        "ASSESSMENT_APPROVAL_PENDING",
        "ASSESSMENT_APPROVAL_REJECTED",
    }
)
LEARNING_CLASS_EVENTS = frozenset({"PRACTICE_PUBLISHED"})


class LearningNotificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_event_id: UUID
    event_type: LearningEventType
    school_id: UUID
    class_id: UUID
    resource_type: LearningResourceType
    resource_id: UUID
    student_id: UUID | None = None

    @model_validator(mode="after")
    def validate_resource_and_recipient(self) -> Self:
        if self.resource_type != LEARNING_RESOURCE_BY_EVENT[self.event_type]:
            raise ValueError("Resource type does not match the event type")
        expects_student = self.event_type in LEARNING_STUDENT_EVENTS
        if (self.student_id is not None) != expects_student:
            raise ValueError("Student ID does not match the event type")
        return self


class LearningNotificationReceipt(BaseModel):
    outbox_event_id: UUID
    deduped: bool


class NotificationResponse(BaseModel):
    id: UUID
    type: str
    payload_json: dict
    read: bool
    created_at: datetime


class NotificationListResponse(BaseModel):
    items: list[NotificationResponse]
    unread_count: int
    next_cursor: str | None = None


class MarkReadResponse(BaseModel):
    id: UUID
    read: bool
