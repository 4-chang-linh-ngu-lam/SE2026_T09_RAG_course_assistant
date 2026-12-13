from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.common.types import DocumentFormat
from app.modules.notes.public import PersonalNoteDTO
from app.modules.versions.public import ReaderOutlineEntry, ReaderPage


class GrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID


class ClassDocumentGrantDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    school_id: UUID
    class_id: UUID
    document_id: UUID
    granted_by_user_id: UUID
    revoked_by_user_id: UUID | None
    is_active: bool
    granted_at: datetime
    revoked_at: datetime | None
    serving_version_number: int | None = None


class ReaderDocumentDTO(BaseModel):
    id: UUID
    school_id: UUID
    owner_user_id: UUID
    owner_display_name: str | None
    title: str
    description: str | None
    format: DocumentFormat
    created_at: datetime
    updated_at: datetime
    current_version: int
    page_count: int | None
    processing_status: Literal["SUCCESS"] = "SUCCESS"


class ClassDocumentSummaryDTO(ReaderDocumentDTO):
    serving_version: int


class DocumentReaderDTO(BaseModel):
    document: ReaderDocumentDTO
    is_source_accessible: bool
    serving_version: int | None
    viewing_version: int | None
    outline: list[ReaderOutlineEntry]
    pages: list[ReaderPage]
    notes: list[PersonalNoteDTO]
    revoked_reason: str | None = None
    is_bookmarked: bool = False


class ActiveGrantItem(BaseModel):
    document_id: UUID
    school_id: UUID
    title: str
    format: DocumentFormat
    serving_version_id: UUID
    serving_version_number: int
    canonical_schema_version: str | None
    canonical_sha256: str | None
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"] = "CLASS_GRANT"


class ActiveGrantsResponse(BaseModel):
    class_id: UUID
    items: list[ActiveGrantItem]


class LocateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: UUID
    school_id: UUID
    document_version_id: UUID
    source_id: str = Field(min_length=1, max_length=256)
    source_spans: list[tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(gt=0)]]] = Field(
        min_length=1, max_length=32
    )
    # Markdown projection the caller computed the offsets on. Offsets from another
    # projection point at other text, so a mismatch is refused instead of mislocated.
    projection_version: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_spans(self) -> "LocateRequest":
        for start, end in self.source_spans:
            if start >= end:
                raise ValueError("source_spans must satisfy start < end")
        return self


class SourceLocationDTO(BaseModel):
    document_name: str
    page: int | None = None
    slide: int | None = None
    section: str | None = None


class LocationResponseDTO(BaseModel):
    class_id: UUID
    school_id: UUID
    document_version_id: UUID
    source_id: str
    location: SourceLocationDTO | None
