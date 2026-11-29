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

from learning_service.config import Settings, settings
from learning_service.service_auth import service_auth_config

bearer = HTTPBearer(auto_error=False)


def require_service_jwt(
    *, scopes: Iterable[str], callers: Iterable[str], configuration: Settings = settings
):
    required, trusted = frozenset(scopes), frozenset(callers)
    if not required or not trusted:
        raise ValueError("Internal route requires an explicit scope and caller")

    def authenticate(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if credentials is None:
            raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
        if (
            configuration.service_jwt_identity != "learning"
            or configuration.service_jwt_expected_audience != "learning"
        ):
            raise HTTPException(503, "SERVICE_AUTH_UNAVAILABLE")
        try:
            principal = verify_service_jwt(
                credentials.credentials,
                service_auth_config(configuration),
                required_scopes=required,
                audience="learning",
            )
        except ServiceJwtConfigurationError:
            raise HTTPException(503, "SERVICE_AUTH_UNAVAILABLE") from None
        except InsufficientServiceScope:
            raise HTTPException(403, "FORBIDDEN") from None
        except InvalidServiceJwt:
            raise HTTPException(
                401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"}
            ) from None
        if principal.service_id not in trusted:
            raise HTTPException(403, "FORBIDDEN")
        return principal

    return authenticate
