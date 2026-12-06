"""FastAPI adapter for the shared Lumi Service JWT verifier."""

import logging
from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lumi_service_auth import (
    InsufficientServiceScope,
    InvalidServiceJwt,
    ServiceJwtConfigurationError,
    ServicePrincipal,
    verify_service_jwt,
)

from document_service.config import Settings, settings
from document_service.core_identity import CoreIdentityClient, CoreIdentityError
from document_service.service_auth import service_auth_config

service_bearer = HTTPBearer(auto_error=False, scheme_name="ServiceJWT")
_LOGGER = logging.getLogger(__name__)
DOCUMENT_SERVICE_IDENTITY = "document"
DOCUMENT_SERVICE_AUDIENCE = "document"
DOCUMENT_AI_CALLER = "ai"


class DocumentAiScope(StrEnum):
    FILE_READ = "document:file:read"
    RAG_SCOPE_READ = "document:rag_scope:read"
    RAG_SCOPE_VALIDATE = "document:rag_scope:validate"
    INDEX_REBUILD = "document:index:rebuild"
    INDEX_REBUILD_STATUS = "document:index:rebuild:status"


DOCUMENT_AI_OPERATION_SCOPES = {
    "GET /internal/v1/versions/{version_id}/file": DocumentAiScope.FILE_READ,
    "GET /internal/v1/classrooms/{classroom_id}/rag-scope": DocumentAiScope.RAG_SCOPE_READ,
    "POST /internal/v1/rag-scope/validate": DocumentAiScope.RAG_SCOPE_VALIDATE,
    "POST /internal/v1/versions/{version_id}/index-rebuilds": DocumentAiScope.INDEX_REBUILD,
    "GET /internal/v1/versions/{version_id}/index-rebuilds/{job_id}": DocumentAiScope.INDEX_REBUILD_STATUS,
}

DOCUMENT_INTERNAL_CALLERS = {
    DocumentAiScope.FILE_READ: {DOCUMENT_AI_CALLER},
    DocumentAiScope.RAG_SCOPE_READ: {DOCUMENT_AI_CALLER, "learning"},
    DocumentAiScope.RAG_SCOPE_VALIDATE: {DOCUMENT_AI_CALLER, "learning"},
    DocumentAiScope.INDEX_REBUILD: {DOCUMENT_AI_CALLER},
    DocumentAiScope.INDEX_REBUILD_STATUS: {DOCUMENT_AI_CALLER},
}


def require_service_jwt(
    *,
    required_scopes: Iterable[str],
    allowed_callers: Iterable[str],
    configuration: Settings = settings,
):
    """Create an internal-route dependency; each route supplies its approved scope."""
    if isinstance(required_scopes, (str, bytes)) or isinstance(allowed_callers, (str, bytes)):
        raise TypeError("Service JWT scopes and callers must be collections of strings")
    scopes = frozenset(required_scopes)
    callers = frozenset(allowed_callers)
    if not scopes or any(not isinstance(scope, str) or not scope.strip() for scope in scopes):
        raise ValueError("At least one non-empty Service JWT scope is required")
    if not callers or any(not isinstance(caller, str) or not caller.strip() for caller in callers):
        raise ValueError("At least one trusted service caller is required")

    def authenticate(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None,
            Depends(service_bearer),
        ],
    ) -> ServicePrincipal:
        if credentials is None:
            raise HTTPException(
                status_code=401,
                detail="UNAUTHENTICATED",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if (
            configuration.service_jwt_identity != DOCUMENT_SERVICE_IDENTITY
            or configuration.service_jwt_expected_audience != DOCUMENT_SERVICE_AUDIENCE
        ):
            raise HTTPException(status_code=503, detail="SERVICE_AUTH_UNAVAILABLE") from None
        try:
            principal = verify_service_jwt(
                credentials.credentials,
                service_auth_config(configuration),
                required_scopes=scopes,
                audience=DOCUMENT_SERVICE_AUDIENCE,
            )
        except ServiceJwtConfigurationError:
            raise HTTPException(status_code=503, detail="SERVICE_AUTH_UNAVAILABLE") from None
        except InsufficientServiceScope:
            raise HTTPException(status_code=403, detail="FORBIDDEN") from None
        except InvalidServiceJwt:
            raise HTTPException(
                status_code=401,
                detail="UNAUTHENTICATED",
                headers={"WWW-Authenticate": "Bearer"},
            ) from None
        if principal.service_id not in callers:
            raise HTTPException(status_code=403, detail="FORBIDDEN")
        return principal

    return authenticate


def require_document_ai_scope(scope: DocumentAiScope, *, configuration: Settings = settings):
    if scope not in DOCUMENT_AI_OPERATION_SCOPES.values():
        raise ValueError("The scope is not registered for a Document internal operation")
    return require_service_jwt(
        required_scopes={scope.value},
        allowed_callers=DOCUMENT_INTERNAL_CALLERS[scope],
        configuration=configuration,
    )


user_bearer = HTTPBearer(auto_error=False, scheme_name="UserJWT")


async def require_document_user(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(user_bearer),
    ],
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="UNAUTHENTICATED",
            headers={"WWW-Authenticate": "Bearer"},
        )
    correlation_id = getattr(request.state, "correlation_id", None)
    try:
        http_client = getattr(request.app.state, "core_http_client", None)
        if http_client is None:
            raise CoreIdentityError("Core identity client is unavailable")
        identity_client = CoreIdentityClient(client=http_client)
        principal = await identity_client.introspect(
            credentials.credentials,
            correlation_id=correlation_id,
        )
    except CoreIdentityError as error:
        _LOGGER.warning("Core identity verification unavailable; error_type=%s", type(error).__name__)
        raise HTTPException(status_code=503, detail="IDENTITY_UNAVAILABLE") from None
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail="UNAUTHENTICATED",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal
