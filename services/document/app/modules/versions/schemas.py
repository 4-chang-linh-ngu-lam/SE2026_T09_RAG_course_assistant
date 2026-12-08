from datetime import datetime
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.common.types import AcceptanceMode, DocumentFormat, ProcessingStatus


class VersionActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve_held_blocks: bool = False
    approved_block_ids: list[str] | None = None


class ApproveBlocksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve_held_blocks: bool = False
    approved_block_ids: list[str] | None = None


class HeldBlockItemDTO(BaseModel):
    page: int = Field(ge=1)
    block_id: str | None = None
    type: str
    hold_reasons: list[str] = Field(default_factory=list)


class TutorCoverageDTO(BaseModel):
    total_blocks: int
    usable_blocks: int
    held_blocks: int
    review_approved_blocks: int
    total_chars: int
    usable_chars: int
    usable_ratio: float
    held_block_types: dict[str, int] = Field(default_factory=dict)
    held_items: list[HeldBlockItemDTO] = Field(default_factory=list)


class DocumentVersionDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    file_type: DocumentFormat
    mime_type: str
    file_size_bytes: int
    page_count: int | None
    processing_status: ProcessingStatus
    acceptance_mode: AcceptanceMode | None
    accepted_by_user_id: UUID | None
    accepted_at: datetime | None
    review_summary: dict | None = Field(
        validation_alias=AliasChoices("review_summary", "review_summary_json")
    )
    tutor_coverage: TutorCoverageDTO | None = None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    is_serving: bool = False
    is_superseded: bool = False


class ReaderOutlineEntry(BaseModel):
    id: str
    label: str
    page_number: int = Field(ge=1)


class ReaderPage(BaseModel):
    page_number: int = Field(ge=1)
    title: str
    paragraphs: list[str] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)


class ReaderProjection(BaseModel):
    outline: list[ReaderOutlineEntry]
    pages: list[ReaderPage]
