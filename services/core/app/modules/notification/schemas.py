from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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


class CoreEventResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: str = Field(min_length=1, max_length=100)
    event_version: int = Field(gt=0)
    occurred_at: datetime
    payload: dict


class CoreEventResolutionResponse(BaseModel):
    resolved: Literal[True] = True
    recipient_ids: list[UUID]
    safe_payload: dict


class CoreRecipientResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classroom_id: UUID
    recipient_kind: Literal["STUDENTS", "LECTURERS", "USERS"]
    user_ids: list[UUID] = Field(default_factory=list, max_length=500)
    exclude_user_ids: list[UUID] = Field(default_factory=list, max_length=500)


class CoreRecipientResolutionResponse(BaseModel):
    resolved: Literal[True] = True
    recipient_ids: list[UUID]
