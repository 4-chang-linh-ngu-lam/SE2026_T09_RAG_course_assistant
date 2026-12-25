from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.common.pagination import Page
from app.modules.social.schemas import AuthorSummary

__all__ = [
    "PostCreateRequest",
    "PostListResponse",
    "PostResponse",
    "PostUpdateRequest",
]


class PostCreateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str = Field(..., min_length=1, max_length=10000)

    @field_validator("body")
    @classmethod
    def validate_body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Post body cannot be empty or contain only whitespace")
        return value


class PostUpdateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str = Field(..., min_length=1, max_length=10000)

    @field_validator("body")
    @classmethod
    def validate_body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Post body cannot be empty or contain only whitespace")
        return value


class PostResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    class_id: UUID
    author: AuthorSummary
    body: str
    created_at: datetime
    updated_at: datetime
    comment_count: int = 0


class PostListResponse(Page[PostResponse]):
    pass
