from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from learning_service.core_clients import CoreClientError

bearer = HTTPBearer(auto_error=False)


async def require_user(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
):
    if credentials is None:
        raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
    client = getattr(request.app.state, "core_identity_client", None)
    if client is None:
        raise HTTPException(503, "IDENTITY_UNAVAILABLE")
    try:
        principal = await client.introspect(
            credentials.credentials, getattr(request.state, "correlation_id", None)
        )
    except CoreClientError:
        raise HTTPException(503, "IDENTITY_UNAVAILABLE") from None
    if principal is None:
        raise HTTPException(401, "UNAUTHENTICATED", headers={"WWW-Authenticate": "Bearer"})
    return principal


async def authorize(request: Request, user, session: Session, classroom_id, action: str):
    client = getattr(request.app.state, "core_authorization_client", None)
    if client is None:
        raise HTTPException(503, "AUTHORIZATION_UNAVAILABLE")
    # Release any read transaction before the network call. Mutations start in explicit transactions.
    session.rollback()
    try:
        allowed = await client.check(
            user_id=user.sub,
            classroom_id=classroom_id,
            action=action,
            correlation_id=getattr(request.state, "correlation_id", None),
        )
    except CoreClientError:
        raise HTTPException(503, "AUTHORIZATION_UNAVAILABLE") from None
    if not allowed:
        raise HTTPException(403, "FORBIDDEN")
