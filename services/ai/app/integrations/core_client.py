import hashlib
import time
from enum import StrEnum
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.common.errors import AppError
from app.config import Settings
from app.integrations.http import request_model, service_headers

Role = Literal["STUDENT", "LECTURER", "ADMIN"]
ClassStatus = Literal["ACTIVE", "ARCHIVED"]
TeachingRole = Literal["PRIMARY", "ASSISTING"]


class ClassAction(StrEnum):
    USE_AI_TUTOR = "use_ai_tutor"
    READ_OWN_HISTORY = "read_own_history"
    READ_DOCUMENT_SOURCE = "read_document_source"
    PARTICIPATE_CURRENT_CLASS = "participate_current_class"


class CurrentUser(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    school_id: UUID | None
    roles: tuple[Role, ...]
    status: Literal["ACTIVE", "LOCKED", "PENDING_VERIFICATION"]


class ClassInfo(BaseModel):
    id: UUID
    school_id: UUID
    status: ClassStatus
    grade_level: int = Field(strict=True, ge=6, le=12)
    name: str | None = None
    teaching_role: TeachingRole | None = None


class AccessDecision(BaseModel):
    allowed: StrictBool
    class_id: UUID
    user_id: UUID
    action: ClassAction
    school_id: UUID | None = None
    class_status: ClassStatus | None = None
    teaching_role: TeachingRole | None = None


class _IntrospectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: StrictBool
    sub: UUID | None = None
    roles: list[Role] | None = None
    school_id: UUID | None = None


_BURST_CACHE_TTL_S = 3.0
_BURST_CACHE_MAX_ENTRIES = 512


class CoreClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self.origin = settings.core_api_url
        self._introspect_cache: dict[str, tuple[float, CurrentUser]] = {}
        self._access_cache: dict[tuple[UUID, UUID, ClassAction], tuple[float, AccessDecision]] = {}

    @staticmethod
    def _prune_cache(cache: dict, now: float) -> None:
        if len(cache) < _BURST_CACHE_MAX_ENTRIES:
            return
        expired = [k for k, (exp, _) in cache.items() if exp <= now]
        for k in expired:
            cache.pop(k, None)
        if len(cache) >= _BURST_CACHE_MAX_ENTRIES:
            cache.clear()

    async def introspect_token(self, token: str, correlation_id: str) -> CurrentUser:
        if not token or not token.strip() or len(token) > 4096:
            raise AppError(401)
        token_key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = time.monotonic()
        cached = self._introspect_cache.get(token_key)
        if cached is not None and cached[0] > now:
            return cached[1]
        result = await request_model(
            self.client,
            self.origin,
            "/internal/v1/auth/introspect",
            _IntrospectResponse,
            method="POST",
            payload={"access_token": token},
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="core",
                scope="core:auth:introspect",
            ),
            preserve_statuses=(401, 403),
            retry_transient=True,
        )
        if not result.active:
            raise AppError(401)
        if result.sub is None or result.roles is None or not result.roles:
            raise AppError(503)
        user = CurrentUser(
            id=result.sub,
            roles=tuple(result.roles),
            school_id=result.school_id,
            status="ACTIVE",
        )
        self._prune_cache(self._introspect_cache, now)
        self._introspect_cache[token_key] = (now + _BURST_CACHE_TTL_S, user)
        return user

    async def verify_session(self, token: str, user_id: UUID, correlation_id: str) -> CurrentUser:
        user = await self.introspect_token(token, correlation_id)
        if user.id != user_id:
            raise AppError(401)
        return user

    async def get_class(
        self, class_id: UUID, user: CurrentUser, token: str, correlation_id: str
    ) -> ClassInfo:
        result = await request_model(
            self.client,
            self.origin,
            f"/api/v1/classes/{class_id}",
            ClassInfo,
            headers={"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id},
            public_core=True,
            retry_transient=True,
        )
        if result.id != class_id or result.school_id != user.school_id:
            raise AppError(404)
        return result

    async def check_access(
        self, class_id: UUID, user: CurrentUser, action: ClassAction, correlation_id: str
    ) -> AccessDecision:
        if user.school_id is None or user.status != "ACTIVE":
            raise AppError(404)
        cache_key = (user.id, class_id, action)
        now = time.monotonic()
        cached = self._access_cache.get(cache_key)
        if cached is not None and cached[0] > now and cached[1].school_id == user.school_id:
            return cached[1]
        decision = await request_model(
            self.client,
            self.origin,
            f"/internal/v1/classes/{class_id}/access",
            AccessDecision,
            params={"user_id": str(user.id), "action": action.value},
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="core",
                scope="core:check_access",
            ),
            preserve_statuses=(401, 403),
            retry_transient=True,
        )
        if (decision.class_id, decision.user_id, decision.action) != (class_id, user.id, action):
            raise AppError(503)
        if decision.allowed and decision.school_id != user.school_id:
            raise AppError(503)
        if decision.allowed:
            self._prune_cache(self._access_cache, now)
            self._access_cache[cache_key] = (now + _BURST_CACHE_TTL_S, decision)
        return decision
