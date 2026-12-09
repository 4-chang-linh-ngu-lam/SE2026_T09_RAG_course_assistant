"""Strict Document API DTOs. AI-facing scope DTOs remain proposals pending confirmation."""

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

DEFAULT_DOCUMENT_PAGE_SIZE = 20
MAX_DOCUMENT_PAGE_SIZE = 100


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DocumentLifecycle(StrEnum):
    ACTIVE = "ACTIVE"
    DELETING = "DELETING"
    DELETED = "DELETED"


class FileStatus(StrEnum):
    UPLOADING = "UPLOADING"
    STORED = "STORED"
    FAILED = "FAILED"


class IngestionStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class DocumentAuthorizationAction(StrEnum):
    DOCUMENT_READ = "DOCUMENT_READ"
    DOCUMENT_SHARE = "DOCUMENT_SHARE"
    DOCUMENT_MANAGE = "DOCUMENT_MANAGE"


class DocumentVersionSummary(ContractModel):
    id: UUID
    version_number: Annotated[StrictInt, Field(gt=0)]
    file_status: FileStatus


class DocumentRead(ContractModel):
    id: UUID
    owner_id: UUID
    title: StrictStr
    status: DocumentLifecycle
    latest_version: DocumentVersionSummary | None
    active_rag_version: DocumentVersionSummary | None
    ingestion_status: IngestionStatus | None
    rag_ready: StrictBool
    created_at: AwareDatetime
    updated_at: AwareDatetime


class DocumentVersionRead(ContractModel):
    id: UUID
    document_id: UUID
    version_number: Annotated[StrictInt, Field(gt=0)]
    original_filename: StrictStr | None
    mime_type: StrictStr | None
    size_bytes: Annotated[StrictInt, Field(ge=0)] | None
    file_status: FileStatus
    created_at: AwareDatetime
    stored_at: AwareDatetime | None


class GrantRead(ContractModel):
    id: UUID
    document_id: UUID
    classroom_id: UUID
    granted_by: UUID
    granted_at: AwareDatetime
    revoked_at: AwareDatetime | None


class IngestionJobRead(ContractModel):
    id: UUID
    version_id: UUID
    status: IngestionStatus
    error_code: StrictStr | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    completed_at: AwareDatetime | None


class DocumentCreateRequest(ContractModel):
    title: StrictStr


class DocumentPatchRequest(ContractModel):
    title: StrictStr


class GrantCreateRequest(ContractModel):
    """Grant access to one classroom using its UUID string from the HTTP DTO."""

    classroom_id: Annotated[UUID, Field(strict=False)]


class DocumentPage(ContractModel):
    """Accepted cursor response shape; query implementation belongs to DOC-05."""

    items: list[DocumentRead]
    next_cursor: StrictStr | None = None


class DocumentPageQuery(ContractModel):
    cursor: StrictStr | None = None
    limit: Annotated[
        StrictInt,
        Field(ge=1, le=MAX_DOCUMENT_PAGE_SIZE),
    ] = DEFAULT_DOCUMENT_PAGE_SIZE


class DocumentVersionPage(ContractModel):
    items: list[DocumentVersionRead]
    next_cursor: StrictStr | None = None


class GrantPage(ContractModel):
    items: list[GrantRead]
    next_cursor: StrictStr | None = None


class IngestionJobPage(ContractModel):
    items: list[IngestionJobRead]
    next_cursor: StrictStr | None = None


class CoreAuthorizationCheckRequest(ContractModel):
    user_id: UUID
    resource_type: Literal["class"]
    resource_id: UUID
    action: DocumentAuthorizationAction


class CoreAuthorizationCheckResponse(ContractModel):
    allowed: StrictBool


class InternalFileResponseHeaders(ContractModel):
    """Headers for the proposed binary response; this is not a JSON body DTO."""

    content_length: Annotated[StrictInt, Field(ge=0)]
    content_type: StrictStr
    content_sha256: Annotated[StrictStr, Field(pattern=r"^[0-9A-Fa-f]{64}$")]


class RagScopeDocumentRef(ContractModel):
    """AI-facing reference proposal; exact cross-team shape is pending confirmation."""

    document_id: UUID
    version_id: UUID
    index_ref: StrictStr


class ClassroomRagScopeResponse(ContractModel):
    classroom_id: UUID
    documents: list[RagScopeDocumentRef]


class RagScopeValidationRequest(ContractModel):
    classroom_id: UUID
    documents: list[RagScopeDocumentRef]


class RagScopeValidationResponse(ContractModel):
    valid: StrictBool
    invalid_documents: list[RagScopeDocumentRef]


class IndexRebuildRequest(ContractModel):
    recovery_key: UUID
    document_id: UUID
    expected_index_ref: StrictStr = Field(min_length=1, max_length=512)


class IndexRebuildReceipt(ContractModel):
    recovery_key: UUID
    job_id: UUID
    document_id: UUID
    version_id: UUID
    status: IngestionStatus
    index_ref: StrictStr | None = None
    error_code: StrictStr | None = None
    active_version: StrictBool
    authorized: StrictBool
    reused_current: StrictBool = False


class DocumentErrorDetail(ContractModel):
    code: StrictStr
    message: StrictStr
    correlation_id: UUID
    details: dict[str, object] = Field(default_factory=dict)


class DocumentErrorEnvelope(ContractModel):
    error: DocumentErrorDetail


class CoreCorrelationErrorDetail(ContractModel):
    code: StrictStr
    message: StrictStr
    correlation_id: UUID


class CoreErrorEnvelope(ContractModel):
    """Reference shape currently emitted by Core; not Document's selected body shape."""

    error: CoreCorrelationErrorDetail


def public_contract_models() -> tuple[type[BaseModel], ...]:
    return (
        DocumentRead,
        DocumentVersionRead,
        GrantRead,
        IngestionJobRead,
        DocumentCreateRequest,
        DocumentPatchRequest,
        GrantCreateRequest,
        DocumentPage,
        DocumentPageQuery,
        DocumentVersionPage,
        GrantPage,
        IngestionJobPage,
        DocumentErrorEnvelope,
        CoreErrorEnvelope,
    )


def internal_contract_models() -> tuple[type[BaseModel], ...]:
    return (
        CoreAuthorizationCheckRequest,
        CoreAuthorizationCheckResponse,
        InternalFileResponseHeaders,
        RagScopeDocumentRef,
        ClassroomRagScopeResponse,
        RagScopeValidationRequest,
        RagScopeValidationResponse,
        IndexRebuildRequest,
        IndexRebuildReceipt,
    )
