from collections.abc import Mapping
from typing import Annotated, Literal, Protocol
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.common.errors import AppError
from app.config import Settings
from app.integrations.http import request_model, service_headers

SourceID = Annotated[str, Field(strict=True, min_length=1, max_length=256)]


class ActiveGrant(BaseModel):
    model_config = ConfigDict(frozen=True)

    document_id: UUID
    document_version_id: UUID
    source_id: SourceID
    title: str | None = None
    version_number: int | None = None
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"] = "CLASS_GRANT"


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

    @property
    def document_ids(self) -> frozenset[UUID]:
        return frozenset(grant.document_id for grant in self.grants)


class _DocumentActiveGrantItem(BaseModel):
    document_id: UUID
    school_id: UUID
    serving_version_id: UUID
    serving_version_number: int | None = Field(default=None, ge=1)
    title: str | None = None
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"] = "CLASS_GRANT"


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


class DocumentPort(Protocol):
    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot: ...


async def optional_grants(
    document: DocumentPort,
    class_id: UUID,
    school_id: UUID,
    correlation_id: str,
    *,
    owner_user_id: UUID | None = None,
) -> GrantSnapshot | None:
    try:
        grants = (
            await document.active_grants(class_id, school_id, correlation_id)
            if owner_user_id is None
            else await document.active_grants(
                class_id, school_id, correlation_id, owner_user_id=owner_user_id
            )
        )
    except AppError:
        return None
    return grants if (grants.class_id, grants.school_id) == (class_id, school_id) else None


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_FIGURE_BYTES = 5 * 1024 * 1024


async def optional_figure_png(
    document: object, document_id: str, version_id: str, block_id: str, correlation_id: str
) -> bytes | None:
    """Figure PNG from Document, or ``None`` (missing, revoked, unavailable: never fatal)."""
    fetch = getattr(document, "figure_png", None)
    if fetch is None:
        return None
    try:
        content = await fetch(document_id, version_id, block_id, correlation_id)
    except AppError:
        return None
    if not isinstance(content, bytes) or not content.startswith(PNG_MAGIC):
        return None
    return content if len(content) <= MAX_FIGURE_BYTES else None


class HttpDocumentClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings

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
            headers=service_headers(self.settings.document_service_key, correlation_id),
        )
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
        if payload.class_id != class_id or any(
            item.school_id != school_id for item in payload.items
        ):
            raise AppError(503)
        try:
            grants = tuple(
                ActiveGrant(
                    document_id=item.document_id,
                    document_version_id=item.serving_version_id,
                    source_id=str(item.serving_version_id),
                    title=item.title,
                    version_number=item.serving_version_number,
                    access_scope=item.access_scope,
                )
                for item in payload.items
            )
            return GrantSnapshot(class_id=class_id, school_id=school_id, grants=grants)
        except ValueError:
            raise AppError(503) from None

    async def figure_png(
        self, document_id: str, version_id: str, block_id: str, correlation_id: str
    ) -> bytes:
        if self.settings.document_mode != "http" or self.settings.document_api_url is None:
            raise AppError(503)
        path = (
            f"/internal/v1/documents/{UUID(document_id)}/versions/{UUID(version_id)}"
            f"/figures/{quote(block_id, safe='')}"
        )
        try:
            response = await self.client.get(
                f"{str(self.settings.document_api_url).rstrip('/')}{path}",
                headers=service_headers(self.settings.document_service_key, correlation_id),
            )
        except httpx.HTTPError:
            raise AppError(503) from None
        if response.status_code != 200:
            raise AppError(404 if response.status_code == 404 else 503)
        return response.content


class LocalDevDocumentClient:
    """Exact school/class scoped fixture grants for local development."""

    def __init__(self, snapshots: Mapping[tuple[UUID, UUID], GrantSnapshot] | None = None):
        self.snapshots = dict(snapshots or {})

    async def active_grants(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        owner_user_id: UUID | None = None,
    ) -> GrantSnapshot:
        del owner_user_id
        snapshot = self.snapshots.get((school_id, class_id))
        if snapshot is None or (snapshot.class_id, snapshot.school_id) != (class_id, school_id):
            raise AppError(503)
        return snapshot
