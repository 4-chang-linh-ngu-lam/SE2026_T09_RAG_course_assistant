from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.common.auth_dependencies import require_service_scopes
from app.common.db import get_db
from app.common.errors import AppError
from app.common.security import decode_access_token
from app.common.service_jwt import ServicePrincipal
from app.modules.identity.models import AuthSession
from app.modules.identity.public import get_current_user_snapshot

INTROSPECTION_SCOPE = "core:auth:introspect"
ALLOWED_INTROSPECTION_CALLERS = frozenset({"document", "learning", "ai", "notification"})

_service_auth = require_service_scopes(INTROSPECTION_SCOPE, audience="core")


class UserTokenIntrospectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_token: SecretStr = Field(min_length=1, max_length=8192)


class UserTokenIntrospectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: bool
    sub: UUID | None = None
    roles: list[str] | None = None
    school_id: UUID | None = None


def authorize_introspection_caller(principal: ServicePrincipal) -> ServicePrincipal:
    if (
        principal.service_id not in ALLOWED_INTROSPECTION_CALLERS
        or INTROSPECTION_SCOPE not in principal.scopes
    ):
        raise AppError(403, "Internal service caller is not authorized")
    return principal


def require_introspection_service(
    principal: Annotated[ServicePrincipal, Depends(_service_auth)],
) -> ServicePrincipal:
    return authorize_introspection_caller(principal)


router = APIRouter(prefix="/internal/v1/auth", tags=["Internal Identity"])


@router.post(
    "/introspect",
    response_model=UserTokenIntrospectionResponse,
    response_model_exclude_none=True,
    responses={
        401: {"description": "Service authentication required"},
        403: {"description": "Service caller is not authorized"},
        503: {"description": "Identity verification is temporarily unavailable"},
    },
)
def introspect_user_access_token(
    body: UserTokenIntrospectionRequest,
    _caller: Annotated[ServicePrincipal, Depends(require_introspection_service)],
    session: Annotated[Session, Depends(get_db)],
    response: Response,
) -> UserTokenIntrospectionResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        claims = decode_access_token(body.access_token.get_secret_value())
    except jwt.InvalidTokenError:
        # Invalid user credentials are a normal introspection result, not a service failure.
        return UserTokenIntrospectionResponse(active=False)
    except RuntimeError as exc:
        raise AppError(503, "Identity verification is temporarily unavailable") from exc

    family_id = claims.session_family_id
    if family_id is None:
        return UserTokenIntrospectionResponse(active=False)

    try:
        user = get_current_user_snapshot(session, claims.sub)
        if (
            user is None
            or user.status != "ACTIVE"
            or user.session_version != claims.session_version
        ):
            return UserTokenIntrospectionResponse(active=False)

        now = datetime.now(UTC)
        active_session = session.scalar(
            select(AuthSession.id).where(
                AuthSession.user_id == claims.sub,
                AuthSession.family_id == family_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
        )
    except SQLAlchemyError as exc:
        raise AppError(503, "Identity verification is temporarily unavailable") from exc

    if active_session is None:
        return UserTokenIntrospectionResponse(active=False)
    return UserTokenIntrospectionResponse(
        active=True,
        sub=user.id,
        roles=user.roles,
        school_id=user.school_id,
    )
