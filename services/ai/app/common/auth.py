import secrets
from typing import Annotated

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr

from app.common.errors import AppError
from app.integrations.core_client import CoreClient, CurrentUser

bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> CurrentUser:
    if credentials is None or not credentials.credentials.strip():
        raise AppError(401)
    core: CoreClient = request.app.state.core
    return await core.introspect_token(credentials.credentials, request.state.correlation_id)


def verify_internal_service_key(
    request: Request,
    service_key: Annotated[str | None, Header(alias="X-Service-Key")] = None,
) -> None:
    _require_service_key(service_key, request.app.state.settings.ai_internal_service_secret)


def verify_analytics_service_key(
    request: Request,
    service_key: Annotated[str | None, Header(alias="X-Service-Key")] = None,
) -> None:
    _require_service_key(service_key, request.app.state.settings.ai_analytics_service_secret)


def _require_service_key(service_key: str | None, expected: SecretStr | None) -> None:
    if expected is None:
        raise AppError(503)
    if service_key is None or not secrets.compare_digest(
        service_key.encode("utf-8"), expected.get_secret_value().encode("utf-8")
    ):
        raise AppError(401)
