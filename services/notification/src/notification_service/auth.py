from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from notification_service.core_clients import CoreIdentityUnavailable

bearer = HTTPBearer(auto_error=False, scheme_name="UserJWT")


async def require_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    if credentials is None:
        raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
    client = getattr(request.app.state, "core_identity_client", None)
    if client is None:
        raise HTTPException(503, "IDENTITY_UNAVAILABLE")
    try:
        user = await client.introspect(
            credentials.credentials, getattr(request.state, "correlation_id", None)
        )
    except CoreIdentityUnavailable:
        raise HTTPException(503, "IDENTITY_UNAVAILABLE") from None
    if user is None:
        raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
    return user
