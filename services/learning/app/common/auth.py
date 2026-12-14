import secrets
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lumi_service_auth import (
    InsufficientServiceScope,
    InvalidServiceJwt,
    ServiceJwtConfigurationError,
    ServiceJwtError,
    ServicePrincipal,
    verify_service_jwt,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.common.errors import AppError
from app.config import Settings
from app.integrations.core_client import CorePort, CurrentUser, Role
from app.integrations.service_auth import service_auth_config

bearer = HTTPBearer(auto_error=False)
service_bearer = HTTPBearer(auto_error=False, scheme_name="ServiceJWT")


def require_service_jwt(*, scopes: set[str], callers: set[str]):
    required_scopes = frozenset(scopes)
    allowed_callers = frozenset(callers)
    if not required_scopes or any(not scope for scope in required_scopes):
        raise ValueError("At least one non-empty service scope is required")
    if not allowed_callers or any(not caller for caller in allowed_callers):
        raise ValueError("At least one service caller is required")

    def verify(
        request: Request,
        credentials: Annotated[
            HTTPAuthorizationCredentials | None,
            Depends(service_bearer),
        ],
    ) -> ServicePrincipal:
        if credentials is None:
            raise AppError(401)
        configuration: Settings = request.app.state.settings
        if configuration.service_jwt_identity != "learning":
            raise AppError(503)
        try:
            principal = verify_service_jwt(
                credentials.credentials,
                service_auth_config(configuration),
                required_scopes=required_scopes,
                audience="learning",
            )
        except InsufficientServiceScope as exc:
            raise AppError(403) from exc
        except ServiceJwtConfigurationError as exc:
            raise AppError(503) from exc
        except (InvalidServiceJwt, ServiceJwtError) as exc:
            raise AppError(401) from exc
        if principal.service_id not in allowed_callers:
            raise AppError(403)
        return principal

    return verify


class AccessClaims(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    sub: UUID
    roles: list[Role]
    session_version: int = Field(strict=True, ge=0)
    exp: int = Field(strict=True)
    iat: int = Field(strict=True)


@dataclass(frozen=True)
class AuthenticatedActor:
    user: CurrentUser
    token: str


async def get_authenticated_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AuthenticatedActor:
    if credentials is None:
        raise AppError(401)
    token = credentials.credentials
    try:
        if request.app.state.settings.core_jwt_secret is not None:
            claims = AccessClaims.model_validate(
                jwt.decode(
                    token,
                    request.app.state.settings.core_jwt_secret.get_secret_value(),
                    algorithms=["HS256"],
                    options={"require": ["sub", "roles", "session_version", "exp", "iat"]},
                )
            )
            subject_id = claims.sub
            if claims.exp <= claims.iat:
                raise AppError(401)
        else:
            payload = jwt.decode(
                token,
                options={"verify_signature": False, "verify_exp": False},
                algorithms=["HS256"],
            )
            subject_id = UUID(payload["sub"])
    except (jwt.InvalidTokenError, ValidationError, TypeError, OverflowError, KeyError, ValueError):
        raise AppError(401) from None
    core: CorePort = request.app.state.core
    user = await core.verify_session(token, subject_id, request.state.correlation_id)
    if user.id != subject_id or user.status != "ACTIVE":
        raise AppError(401)
    return AuthenticatedActor(user=user, token=token)


async def get_current_user(
    actor: Annotated[AuthenticatedActor, Depends(get_authenticated_actor)],
) -> CurrentUser:
    return actor.user


def verify_internal_service_key(
    request: Request,
    service_key: Annotated[str | None, Header(alias="X-Service-Key")] = None,
) -> None:
    _require_service_key(service_key, request.app.state.settings.learning_internal_service_secret)


def verify_analytics_service_key(
    request: Request,
    service_key: Annotated[str | None, Header(alias="X-Service-Key")] = None,
) -> None:
    _require_service_key(service_key, request.app.state.settings.learning_analytics_service_secret)


def _require_service_key(service_key: str | None, expected: SecretStr | None) -> None:
    if expected is None:
        raise AppError(503)
    if service_key is None or not secrets.compare_digest(
        service_key.encode("utf-8"), expected.get_secret_value().encode("utf-8")
    ):
        raise AppError(401)
