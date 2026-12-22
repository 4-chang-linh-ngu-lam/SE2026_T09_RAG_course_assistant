import secrets
from collections.abc import Callable
from typing import Annotated, Protocol
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lumi_service_auth import (
    InsufficientServiceScope,
    InvalidServiceJwt,
    ServiceAuthConfig,
    ServiceJwtConfigurationError,
    ServiceJwtError,
    ServicePrincipal,
    verify_service_jwt,
)
from pydantic import BaseModel, ConfigDict

from app.common.config import settings
from app.common.errors import AppError
from app.common.security import SYSTEM_ROLES, decode_access_token

bearer = HTTPBearer(auto_error=False)
service_bearer = HTTPBearer(auto_error=False, scheme_name="ServiceJWT")
ServiceCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


class CurrentUser(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    status: str
    session_version: int
    roles: list[str]
    school_id: UUID | None = None


def require_school_scope(actor_school_id: UUID | None, resource_school_id: UUID | None) -> None:
    if (
        actor_school_id is None
        or resource_school_id is None
        or actor_school_id != resource_school_id
    ):
        raise AppError(404)


class UserLookup(Protocol):
    def __call__(self, user_id: UUID) -> CurrentUser | None: ...


def get_user_lookup() -> UserLookup:
    """Identity must supply a DB-backed lookup through its public interface."""

    def unavailable(user_id: UUID) -> CurrentUser | None:
        raise AppError(503, "Identity lookup unavailable")

    return unavailable


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    lookup: Annotated[UserLookup, Depends(get_user_lookup)],
) -> CurrentUser:
    if credentials is None:
        raise AppError(401)
    try:
        claims = decode_access_token(credentials.credentials)
    except jwt.InvalidTokenError as exc:
        raise AppError(401) from exc
    except RuntimeError as exc:
        raise AppError(503, "Authentication unavailable") from exc
    user = lookup(claims.sub)
    if (
        user is None
        or user.id != claims.sub
        or user.status != "ACTIVE"
        or user.session_version != claims.session_version
    ):
        raise AppError(401)
    return user


def require_roles(*roles: str) -> Callable:
    if not roles or not set(roles) <= SYSTEM_ROLES:
        raise ValueError("Expected system roles")

    def check_roles(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
        # Current DB roles are authoritative; roles embedded in JWT may be stale.
        if not set(roles).intersection(user.roles):
            raise AppError(403)
        return user

    return check_roles


def _required_internal_scope(path: str) -> str:
    if path == "/internal/v1/auth/introspect":
        return "core:auth:introspect"
    if path.startswith("/internal/v1/classes/") and path.endswith("/access"):
        return "core:check_access"
    if path == "/internal/v1/calendar/learning-deadlines":
        return "core:calendar:learning-deadlines:write"
    if path == "/internal/v1/notifications/learning-events":
        return "core:notifications:learning-events:write"
    raise AppError(404)


def _verify_scoped_service_token(
    token: str, *, required_scopes: frozenset[str], audience: str
) -> ServicePrincipal:
    trust_map = settings.service_jwt_trusted_keys_json
    if not trust_map:
        raise AppError(503, "Service authentication unavailable")
    config = ServiceAuthConfig(
        service_identity=None,
        issuer=None,
        key_id=None,
        private_key_file=None,
        trusted_keys_json=trust_map,
        expected_audience=audience,
    )
    try:
        return verify_service_jwt(
            token,
            config,
            required_scopes=required_scopes,
            audience=audience,
        )
    except InsufficientServiceScope as exc:
        raise AppError(403) from exc
    except ServiceJwtConfigurationError as exc:
        raise AppError(503, "Service authentication unavailable") from exc
    except (InvalidServiceJwt, ServiceJwtError) as exc:
        raise AppError(401) from exc


def require_service_scopes(*required_scopes: str, audience: str | None = None) -> Callable:
    scopes = frozenset(required_scopes)
    expected_audience = audience or "core"
    if not scopes or any(not scope for scope in scopes):
        raise ValueError("At least one non-empty service scope is required")

    def check_service(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None,
            Depends(service_bearer),
        ],
    ) -> ServicePrincipal:
        if credentials is None:
            raise AppError(401)
        return _verify_scoped_service_token(
            credentials.credentials,
            required_scopes=scopes,
            audience=expected_audience,
        )

    return check_service


def verify_internal_service_key(
    request: Request,
    credentials: ServiceCredentials,
) -> frozenset[str]:
    trust_map = settings.service_jwt_trusted_keys_json
    if trust_map:
        if credentials is not None and credentials.scheme.lower() == "bearer":
            principal = _verify_scoped_service_token(
                credentials.credentials,
                required_scopes=frozenset({_required_internal_scope(request.url.path)}),
                audience="core",
            )
            return principal.scopes

        # Compatibility is limited to the pre-existing class access route; all
        # other internal operations require a scoped Service JWT.
        if request.url.path.startswith("/internal/v1/classes/") and request.url.path.endswith(
            "/access"
        ):
            return _verify_legacy_class_access_key(request)
        raise AppError(401)

    # Local/legacy tests may still exercise the pre-Service-JWT adapter. A
    # configured Cloud Run trust map always selects the Service JWT branch.
    return _verify_legacy_service_key(request)


def _verify_legacy_class_access_key(request: Request) -> frozenset[str]:
    return _verify_legacy_service_key(request)


def _verify_legacy_service_key(request: Request) -> frozenset[str]:
    expected = settings.internal_service_secret
    if expected is None:
        raise AppError(503, "Internal authentication unavailable")
    service_key = request.headers.get("X-Service-Key")
    if service_key is None or not secrets.compare_digest(
        service_key.encode("utf-8"), expected.get_secret_value().encode("utf-8")
    ):
        raise AppError(401)
    return frozenset({"core:check_access", "core:auth:introspect", "core:introspect_auth"})
