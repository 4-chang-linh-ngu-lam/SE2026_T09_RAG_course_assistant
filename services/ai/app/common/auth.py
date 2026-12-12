from collections.abc import Collection
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lumi_service_auth import (
    InsufficientServiceScope,
    InvalidServiceJwt,
    ServiceJwtConfigurationError,
    verify_service_jwt,
)

from app.common.errors import AppError
from app.integrations.core_client import CoreClient, CurrentUser
from app.service_auth import service_auth_config

bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> CurrentUser:
    if credentials is None:
        raise AppError(401)
    core: CoreClient = request.app.state.core
    return await core.introspect_user(credentials.credentials, request.state.correlation_id)


def require_service_callers(required_scope: str, callers: Collection[str]):
    allowed_callers = frozenset(callers)

    async def verify(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        if credentials is None:
            raise AppError(401)
        try:
            principal = verify_service_jwt(
                credentials.credentials,
                service_auth_config(request.app.state.settings),
                required_scopes={required_scope},
                audience="ai",
            )
        except InsufficientServiceScope:
            raise AppError(403) from None
        except InvalidServiceJwt:
            raise AppError(401) from None
        except ServiceJwtConfigurationError:
            raise AppError(503) from None
        if principal.service_id not in allowed_callers:
            raise AppError(403)
        return principal

    return verify
