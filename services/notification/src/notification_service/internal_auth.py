from collections.abc import Iterable
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lumi_service_auth import (
    InsufficientServiceScope,
    InvalidServiceJwt,
    ServiceJwtConfigurationError,
    verify_service_jwt,
)

from notification_service.config import Settings, settings
from notification_service.service_auth import service_auth_config

bearer = HTTPBearer(auto_error=False, scheme_name="ServiceJWT")
EVENTS_WRITE_SCOPE = "notification:events:write"


def require_internal_service(*, callers: Iterable[str], configuration: Settings = settings):
    trusted_callers = frozenset(callers)
    if not trusted_callers:
        raise ValueError("At least one internal service caller is required")

    def authenticate(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        if credentials is None:
            raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
        try:
            principal = verify_service_jwt(
                credentials.credentials,
                service_auth_config(configuration),
                required_scopes={EVENTS_WRITE_SCOPE},
                audience="notification",
            )
        except ServiceJwtConfigurationError:
            raise HTTPException(503, "SERVICE_AUTH_UNAVAILABLE") from None
        except InsufficientServiceScope:
            raise HTTPException(403, "FORBIDDEN") from None
        except InvalidServiceJwt:
            raise HTTPException(
                401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"}
            ) from None
        if principal.service_id not in trusted_callers:
            raise HTTPException(403, "FORBIDDEN")
        return principal

    return authenticate
