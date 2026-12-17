from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Annotated, Literal, Protocol
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator
from rag.indexing.canonical_text import PROJECTION_VERSION
from starlette.concurrency import run_in_threadpool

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
    document_title: str | None = None


class GrantSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    class_id: UUID
    school_id: UUID
    grants: tuple[ActiveGrant, ...]
    # (document_version_id, canonical_sha256) as Document reported them; may be partial.
    # Opaque content tokens: only compared for equality (canonical cache keys).
    canonical_hashes: tuple[tuple[UUID, str], ...] = ()

    @model_validator(mode="after")
    def unique_sources(self) -> "GrantSnapshot":
        if len({grant.source_id for grant in self.grants}) != len(self.grants):
            raise ValueError("Duplicate active source")
        return self

    @property
    def source_ids(self) -> frozenset[str]:
        return frozenset(grant.source_id for grant in self.grants)

    def canonical_sha256(self, document_version_id: UUID) -> str | None:
        for version_id, digest in self.canonical_hashes:
            if version_id == document_version_id:
                return digest
        return None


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


class _DocumentActiveGrantItem(BaseModel):
    document_id: UUID
    school_id: UUID
    serving_version_id: UUID
    serving_version_number: int | None = Field(default=None, ge=1)
    title: str | None = None
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"] = "CLASS_GRANT"
    canonical_sha256: str | None = None


class _ActiveGrantsPayload(BaseModel):
    class_id: UUID
    school_id: UUID | None = None
    grants: tuple[ActiveGrant, ...] | None = None
    items: tuple[_DocumentActiveGrantItem, ...] | None = None

    @model_validator(mode="after")
    def validate_shape(self) -> "_ActiveGrantsPayload":
        if (self.grants is None) == (self.items is None):
            raise ValueError("Expected either grants or items")
        if self.grants is not None and self.school_id is None:
            raise ValueError("Expected school_id with grants")
        return self


class _RagScopeDocumentRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    index_ref: StrictStr = Field(min_length=1, max_length=512)
    title: StrictStr | None = None


class _RagScopePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classroom_id: UUID
    documents: tuple[_RagScopeDocumentRef, ...]


class _RagScopeValidationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    invalid_documents: tuple[_RagScopeDocumentRef, ...]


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


class HttpDocumentClient:
    MAX_CACHED_NAMES = 512

    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self._cache_lock = Lock()
        self._document_names: OrderedDict[UUID, str] = OrderedDict()
        self._document_versions: OrderedDict[UUID, int] = OrderedDict()

    def _remember_document_name(self, document_version_id: UUID, title: str) -> None:
        with self._cache_lock:
            self._document_names[document_version_id] = title
            self._document_names.move_to_end(document_version_id)
            while len(self._document_names) > self.MAX_CACHED_NAMES:
                self._document_names.popitem(last=False)

    def _remember_document_version(self, document_version_id: UUID, version_number: int) -> None:
        with self._cache_lock:
            self._document_versions[document_version_id] = version_number
            self._document_versions.move_to_end(document_version_id)
            while len(self._document_versions) > self.MAX_CACHED_NAMES:
                self._document_versions.popitem(last=False)

    def document_name(self, document_version_id: UUID) -> str | None:
        with self._cache_lock:
            name = self._document_names.get(document_version_id)
            if name is not None:
                self._document_names.move_to_end(document_version_id)
            return name

    def document_version_number(self, document_version_id: UUID) -> int | None:
        with self._cache_lock:
            version_number = self._document_versions.get(document_version_id)
            if version_number is not None:
                self._document_versions.move_to_end(document_version_id)
            return version_number

    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot:
        if self.settings.document_mode != "http":
            raise AppError(503)
        params = {"school_id": str(school_id)}
        if owner_user_id is not None:
            params["owner_user_id"] = str(owner_user_id)
        payload = await request_model(
            self.client,
            self.settings.document_api_url,
            f"/internal/v1/classes/{class_id}/documents/active-grants",
            _ActiveGrantsPayload,
            params=params,
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="document",
                scope="document:rag_scope:read",
            ),
            retry_transient=True,
        )
        if owner_user_id is None and any(
            row.access_scope != "CLASS_GRANT" for row in (payload.items or payload.grants or ())
        ):
            raise AppError(503)
        if payload.grants is not None:
            if (payload.class_id, payload.school_id) != (class_id, school_id):
                raise AppError(503)
            try:
                return GrantSnapshot(
                    class_id=payload.class_id,
                    school_id=payload.school_id,
                    grants=payload.grants,
                )
            except ValueError:
                raise AppError(503) from None
        assert payload.items is not None
        if (
            payload.class_id != class_id
            or payload.school_id not in (None, school_id)
            or any(item.school_id != school_id for item in payload.items)
        ):
            raise AppError(503)
        try:
            for item in payload.items:
                if item.title:
                    self._remember_document_name(item.serving_version_id, item.title)
                if item.serving_version_number is not None:
                    self._remember_document_version(
                        item.serving_version_id, item.serving_version_number
                    )
            grants = tuple(
                ActiveGrant(
                    document_id=item.document_id,
                    document_version_id=item.serving_version_id,
                    source_id=str(item.serving_version_id),
                    access_scope=item.access_scope,
                    document_title=item.title,
                )
                for item in payload.items
            )
            hashes = tuple(
                (item.serving_version_id, item.canonical_sha256)
                for item in payload.items
                if item.canonical_sha256 is not None
            )
            return GrantSnapshot(
                class_id=class_id, school_id=school_id, grants=grants, canonical_hashes=hashes
            )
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
                "documents": [
                    reference.model_dump(mode="json") for reference in references
                ],
            },
            retry_transient=True,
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
        result = await request_model(
            self.client,
            self.settings.document_api_url,
            self.settings.document_locate_path,
            LocationResponse,
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="document",
                scope="document:rag_scope:read",
            ),
            method="POST",
            payload={
                "class_id": str(class_id),
                "school_id": str(school_id),
                "document_version_id": str(grant.document_version_id),
                "source_id": grant.source_id,
                "source_spans": spans,
                # The offsets are positions in this projection; Document refuses with 409
                # when it serves a different one so AI omits page/slide numbers safely.
                "projection_version": PROJECTION_VERSION,
            },
            preserve_statuses=(409,),
        )
        if (result.class_id, result.school_id, result.document_version_id, result.source_id) != (
            class_id,
            school_id,
            grant.document_version_id,
            grant.source_id,
        ):
            raise AppError(503)
        return result.location

    async def canonical_artifact(self, grant: ActiveGrant, correlation_id: str) -> dict | None:
        if self.settings.document_mode != "http" or self.settings.document_api_url is None:
            return None
        url = (
            f"{str(self.settings.document_api_url).rstrip('/')}"
            f"/internal/v1/documents/{grant.document_id}/versions/{grant.document_version_id}/canonical"
        )
        headers = service_headers(
            self.settings,
            correlation_id,
            audience="document",
            scope="document:rag_scope:read",
        )
        for _attempt in range(2):
            try:
                response = await self.client.get(url, headers=headers, timeout=30.0)
            except httpx.HTTPError:
                continue
            if response.status_code == 404:
                return None
            if response.status_code == 200:
                try:
                    payload = await run_in_threadpool(response.json)
                except ValueError as exc:
                    raise AppError(503) from exc
                if isinstance(payload, dict):
                    return payload
                raise AppError(503)
            if response.status_code < 500:
                raise AppError(503)
        raise AppError(503)

    async def figure_png(self, grant: ActiveGrant, block_id: str, correlation_id: str) -> bytes | None:
        """Figure crop for a grant the caller has already checked (tutor figure reading, C7)."""
        if self.settings.document_mode != "http" or self.settings.document_api_url is None:
            return None
        url = (
            f"{str(self.settings.document_api_url).rstrip('/')}"
            f"/internal/v1/documents/{grant.document_id}/versions/{grant.document_version_id}"
            f"/figures/{quote(block_id, safe='')}"
        )
        headers = service_headers(
            self.settings,
            correlation_id,
            audience="document",
            scope="document:rag_scope:read",
        )
        try:
            response = await self.client.get(url, headers=headers, timeout=15.0)
        except httpx.HTTPError:
            return None
        if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0] != "image/png":
            return None
        return response.content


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
