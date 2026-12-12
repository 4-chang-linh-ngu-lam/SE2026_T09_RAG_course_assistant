from collections import OrderedDict
from collections.abc import Mapping
from typing import Annotated, Literal, Protocol
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from app.common.errors import AppError
from app.config import Settings
from app.integrations.http import request_model, service_headers

SourceID = Annotated[str, Field(strict=True, min_length=1, max_length=256)]
SourceSpan = tuple[
    Annotated[int, Field(strict=True, ge=0)], Annotated[int, Field(strict=True, gt=0)]
]


class ActiveGrant(BaseModel):
    model_config = ConfigDict(frozen=True)

    document_id: UUID
    document_version_id: UUID
    source_id: SourceID
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"] = "CLASS_GRANT"
    index_ref: str | None = Field(default=None, min_length=1, max_length=512)


class GrantSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    class_id: UUID
    school_id: UUID
    grants: tuple[ActiveGrant, ...]

    @model_validator(mode="after")
    def unique_sources(self) -> "GrantSnapshot":
        if len({grant.source_id for grant in self.grants}) != len(self.grants):
            raise ValueError("Duplicate active source")
        return self

    @property
    def source_ids(self) -> frozenset[str]:
        return frozenset(grant.source_id for grant in self.grants)


class SourceLocation(BaseModel):
    document_name: str = Field(strict=True, min_length=1, max_length=500)
    page: int | None = Field(default=None, strict=True, ge=1)
    slide: int | None = Field(default=None, strict=True, ge=1)
    section: str | None = Field(default=None, strict=True, max_length=500)


class LocationResponse(BaseModel):
    class_id: UUID
    school_id: UUID
    document_version_id: UUID
    source_id: SourceID
    location: SourceLocation | None


class _RagScopeDocumentRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    index_ref: SourceID


class _RagScopePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classroom_id: UUID
    documents: tuple[_RagScopeDocumentRef, ...]


class _RagScopeValidationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    invalid_documents: tuple[_RagScopeDocumentRef, ...]


class IndexRebuildResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recovery_key: UUID
    job_id: UUID
    document_id: UUID
    version_id: UUID
    status: Literal["PENDING", "PROCESSING", "SUCCEEDED", "FAILED"]
    index_ref: StrictStr | None
    error_code: StrictStr | None
    active_version: StrictBool
    authorized: StrictBool
    reused_current: StrictBool = False


class DocumentPort(Protocol):
    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot: ...

    async def locate(
        self,
        class_id: UUID,
        school_id: UUID,
        grant: ActiveGrant,
        spans: tuple[SourceSpan, ...],
        correlation_id: str,
    ) -> SourceLocation | None: ...

    async def request_index_rebuild(
        self,
        document_id: UUID,
        version_id: UUID,
        recovery_key: UUID,
        expected_index_ref: str,
        correlation_id: str,
    ) -> IndexRebuildResult: ...

    async def get_index_rebuild(
        self,
        document_id: UUID,
        version_id: UUID,
        job_id: UUID,
        recovery_key: UUID,
        expected_index_ref: str,
        correlation_id: str,
    ) -> IndexRebuildResult: ...


class HttpDocumentClient:
    MAX_CACHED_NAMES = 512

    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self._document_names: OrderedDict[UUID, str] = OrderedDict()

    def _remember_document_name(self, document_version_id: UUID, title: str) -> None:
        self._document_names[document_version_id] = title
        self._document_names.move_to_end(document_version_id)
        while len(self._document_names) > self.MAX_CACHED_NAMES:
            self._document_names.popitem(last=False)

    def document_name(self, document_version_id: UUID) -> str | None:
        name = self._document_names.get(document_version_id)
        if name is not None:
            self._document_names.move_to_end(document_version_id)
        return name

    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot:
        if self.settings.document_mode != "http" or owner_user_id is not None:
            raise AppError(503)
        payload = await request_model(
            self.client,
            self.settings.document_api_url,
            f"/internal/v1/classrooms/{class_id}/rag-scope",
            _RagScopePayload,
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="document",
                scope="document:rag_scope:read",
            ),
        )
        if payload.classroom_id != class_id:
            raise AppError(503)
        try:
            grants = tuple(
                ActiveGrant(
                    document_id=reference.document_id,
                    document_version_id=reference.version_id,
                    source_id=str(reference.version_id),
                    index_ref=reference.index_ref,
                )
                for reference in payload.documents
            )
            return GrantSnapshot(class_id=class_id, school_id=school_id, grants=grants)
        except ValueError:
            raise AppError(503) from None

    async def validate_scope(
        self,
        class_id: UUID,
        grants: tuple[ActiveGrant, ...],
        correlation_id: str,
    ) -> None:
        if any(not grant.index_ref for grant in grants):
            raise AppError(503)
        references = tuple(
            _RagScopeDocumentRef(
                document_id=grant.document_id,
                version_id=grant.document_version_id,
                index_ref=grant.index_ref,
            )
            for grant in grants
        )
        result = await request_model(
            self.client,
            self.settings.document_api_url,
            "/internal/v1/rag-scope/validate",
            _RagScopeValidationResponse,
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="document",
                scope="document:rag_scope:validate",
            ),
            method="POST",
            payload={
                "classroom_id": str(class_id),
                "documents": [reference.model_dump(mode="json") for reference in references],
            },
        )
        if not result.valid or result.invalid_documents:
            raise AppError(404)

    async def locate(
        self,
        class_id: UUID,
        school_id: UUID,
        grant: ActiveGrant,
        spans: tuple[SourceSpan, ...],
        correlation_id: str,
        *,
        verified_snapshot: GrantSnapshot | None = None,
    ) -> SourceLocation | None:
        # Re-read grants before sending spans unless caller supplied a fresh verified snapshot.
        snapshot = (
            verified_snapshot
            if verified_snapshot is not None
            else await self.active_grants(class_id, school_id, correlation_id)
        )
        if (snapshot.class_id, snapshot.school_id) != (
            class_id,
            school_id,
        ) or grant not in snapshot.grants:
            raise AppError(404)
        await self.validate_scope(class_id, (grant,), correlation_id)
        return SourceLocation(document_name=self.document_name(grant.document_version_id) or "Tài liệu lớp học")

    async def canonical_artifact(self, grant: ActiveGrant, correlation_id: str) -> dict | None:
        raise AppError(503)

    async def request_index_rebuild(
        self,
        document_id: UUID,
        version_id: UUID,
        recovery_key: UUID,
        expected_index_ref: str,
        correlation_id: str,
    ) -> IndexRebuildResult:
        headers = service_headers(
            self.settings,
            correlation_id,
            audience="document",
            scope="document:index:rebuild",
        )
        headers["Idempotency-Key"] = str(recovery_key)
        result = await request_model(
            self.client,
            self.settings.document_api_url,
            f"/internal/v1/versions/{version_id}/index-rebuilds",
            IndexRebuildResult,
            headers=headers,
            method="POST",
            expected_statuses=(200, 202),
            payload={
                "recovery_key": str(recovery_key),
                "document_id": str(document_id),
                "expected_index_ref": expected_index_ref,
            },
        )
        if (result.recovery_key, result.document_id, result.version_id) != (
            recovery_key,
            document_id,
            version_id,
        ):
            raise AppError(503)
        return result

    async def get_index_rebuild(
        self,
        document_id: UUID,
        version_id: UUID,
        job_id: UUID,
        recovery_key: UUID,
        expected_index_ref: str,
        correlation_id: str,
    ) -> IndexRebuildResult:
        path = (
            f"/internal/v1/versions/{version_id}/index-rebuilds/{job_id}"
            f"?document_id={document_id}&recovery_key={recovery_key}"
            f"&expected_index_ref={quote(expected_index_ref, safe='')}"
        )
        result = await request_model(
            self.client,
            self.settings.document_api_url,
            path,
            IndexRebuildResult,
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="document",
                scope="document:index:rebuild:status",
            ),
        )
        if (
            (result.recovery_key, result.job_id, result.document_id, result.version_id)
            != (recovery_key, job_id, document_id, version_id)
        ):
            raise AppError(503)
        return result


class LocalDevDocumentClient:
    """Fixture grants are exact per school/class; an unknown scope grants nothing."""

    def __init__(
        self,
        snapshots: Mapping[tuple[UUID, UUID] | tuple[UUID, UUID, UUID], GrantSnapshot],
        locations: Mapping[tuple[UUID, UUID, UUID, str, tuple[SourceSpan, ...]], SourceLocation],
    ):
        self.snapshots = dict(snapshots)
        self.locations = dict(locations)

    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot:
        if owner_user_id is not None:
            owned = self.snapshots.get((school_id, class_id, owner_user_id))
            if owned is not None:
                if (owned.class_id, owned.school_id) != (class_id, school_id):
                    raise AppError(503)
                return owned
        snapshot = self.snapshots.get((school_id, class_id))
        if snapshot is None or (snapshot.class_id, snapshot.school_id) != (class_id, school_id):
            raise AppError(503)
        # The class-only fixture cannot establish private library ownership.
        return snapshot.model_copy(
            update={
                "grants": tuple(
                    grant for grant in snapshot.grants if grant.access_scope == "CLASS_GRANT"
                )
            }
        )

    async def locate(
        self,
        class_id: UUID,
        school_id: UUID,
        grant: ActiveGrant,
        spans: tuple[SourceSpan, ...],
        correlation_id: str,
    ) -> SourceLocation | None:
        snapshot = await self.active_grants(class_id, school_id, correlation_id)
        if grant not in snapshot.grants:
            raise AppError(404)
        return self.locations.get(
            (school_id, class_id, grant.document_version_id, grant.source_id, spans)
        )
