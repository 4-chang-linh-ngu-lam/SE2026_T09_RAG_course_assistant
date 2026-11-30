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
    teaching_role: TeachingRole | None = None


class AccessDecision(BaseModel):
    allowed: StrictBool
    class_id: UUID
    user_id: UUID
    action: ClassAction
    school_id: UUID | None = None


class _AuthorizationResponse(BaseModel):
    allowed: StrictBool


class _IntrospectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: StrictBool
    sub: UUID | None = None
    roles: list[Role] | None = None
    school_id: UUID | None = None


class CoreClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self.origin = settings.core_api_url

    async def introspect_user(self, token: str, correlation_id: str) -> CurrentUser:
        result = await request_model(
            self.client,
            self.origin,
            "/internal/v1/auth/introspect",
            _IntrospectionResponse,
            method="POST",
            payload={"access_token": token},
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="core",
                scope="core:auth:introspect",
            ),
            preserve_statuses=(401, 403),
        )
        if not result.active:
            raise AppError(401)
        if result.sub is None or result.roles is None:
            raise AppError(503)
        return CurrentUser(
            id=result.sub,
            roles=tuple(result.roles),
            school_id=result.school_id,
            status="ACTIVE",
        )

    async def verify_session(self, token: str, user_id: UUID, correlation_id: str) -> CurrentUser:
        user = await self.introspect_user(token, correlation_id)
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
        )
        if result.id != class_id or result.school_id != user.school_id:
            raise AppError(404)
        return result

    async def check_access(
        self, class_id: UUID, user: CurrentUser, action: ClassAction, correlation_id: str
    ) -> AccessDecision:
        if user.school_id is None or user.status != "ACTIVE":
            raise AppError(404)
        if action == ClassAction.PARTICIPATE_CURRENT_CLASS and "LECTURER" in user.roles:
            # CORE-04 exposes AI_QUERY for this caller, which is intentionally student scoped.
            raise AppError(403)
        result = await request_model(
            self.client,
            self.origin,
            "/internal/v1/authorization/check",
            _AuthorizationResponse,
            method="POST",
            payload={
                "user_id": str(user.id),
                "resource_type": "class",
                "resource_id": str(class_id),
                "action": "AI_QUERY",
            },
            headers=service_headers(
                self.settings,
                correlation_id,
                audience="core",
                scope="core:check_access",
            ),
            preserve_statuses=(401, 403),
        )
        return AccessDecision(
            allowed=result.allowed,
            class_id=class_id,
            user_id=user.id,
            action=action,
            school_id=user.school_id,
        )
