"""Learning-to-Document checks for current classroom RAG source grants."""

from collections.abc import Callable, Sequence
from uuid import UUID

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from learning_service.config import Settings, settings
from learning_service.service_auth import service_auth_config

DOCUMENT_AUDIENCE = "document"
RAG_SCOPE_READ = "document:rag_scope:read"
RAG_SCOPE_VALIDATE = "document:rag_scope:validate"


class DocumentSourceUnavailable(Exception):
    """Document could not verify current source access."""


class DocumentSourceRejected(Exception):
    """Document rejected caller identity or requested scope."""


class DocumentSourceReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    index_ref: StrictStr


class _RagScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classroom_id: UUID
    documents: list[DocumentSourceReference]


class _RagValidation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: StrictBool
    invalid_documents: list[DocumentSourceReference]


class LearningDocumentSourceClient:
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.AsyncClient | None = None,
        token_issuer: Callable[..., str] = issue_service_jwt,
    ):
        self.configuration = configuration
        self.client = client
        self.token_issuer = token_issuer

    def _token(self, scope: str) -> str:
        if self.configuration.service_jwt_identity != "learning":
            raise DocumentSourceUnavailable("Learning service identity is not configured")
        try:
            return self.token_issuer(
                service_auth_config(self.configuration),
                audience=DOCUMENT_AUDIENCE,
                scopes={scope},
            )
        except ServiceJwtConfigurationError:
            raise DocumentSourceUnavailable("Learning Service JWT is not configured") from None

    async def _request(
        self,
        method: str,
        path: str,
        scope: str,
        correlation_id: UUID,
        *,
        params: dict[str, str] | None = None,
        payload: dict | None = None,
        expected_status: int = 200,
    ) -> bytes:
        origin = self.configuration.document_api_url
        if not origin:
            raise DocumentSourceUnavailable("Document API is not configured")
        headers = {
            "Authorization": f"Bearer {self._token(scope)}",
            "Accept": "application/json",
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        url = f"{origin}{path}"
        try:
            if self.client is not None:
                response = await self.client.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    headers=headers,
                    timeout=httpx.Timeout(self.configuration.document_timeout_seconds),
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.configuration.document_timeout_seconds),
                    follow_redirects=False,
                    trust_env=False,
                    auth=cloud_run_iam_auth(
                        self.configuration.cloud_run_iam_auth_enabled,
                        [self.configuration.document_api_url],
                    ),
                ) as client:
                    response = await client.request(
                        method, url, params=params, json=payload, headers=headers
                    )
        except httpx.RequestError:
            raise DocumentSourceUnavailable("Document source check failed") from None
        if response.status_code in {401, 403, 404}:
            raise DocumentSourceRejected("Document source access was denied")
        if response.status_code != expected_status:
            raise DocumentSourceUnavailable("Document source check was not verified")
        if response.headers.get("X-Correlation-ID") != str(correlation_id):
            raise DocumentSourceUnavailable("Document response correlation did not match")
        return response.content

    async def active_scope(
        self, classroom_id: UUID, correlation_id: UUID
    ) -> tuple[DocumentSourceReference, ...]:
        try:
            body = await self._request(
                "GET",
                f"/internal/v1/classrooms/{classroom_id}/rag-scope",
                RAG_SCOPE_READ,
                correlation_id,
            )
            scope = _RagScope.model_validate_json(body)
        except ValidationError:
            raise DocumentSourceUnavailable("Document RAG scope response is invalid") from None
        if scope.classroom_id != classroom_id:
            raise DocumentSourceUnavailable("Document RAG scope identity mismatched")
        if len({item.version_id for item in scope.documents}) != len(scope.documents):
            raise DocumentSourceUnavailable("Document RAG scope contains duplicate versions")
        return tuple(scope.documents)

    async def validate_references(
        self,
        classroom_id: UUID,
        references: Sequence[DocumentSourceReference],
        correlation_id: UUID,
    ) -> bool:
        if not references:
            return True
        active = await self.active_scope(classroom_id, correlation_id)
        active_by_version = {item.version_id: item for item in active}
        if any(active_by_version.get(item.version_id) != item for item in references):
            return False
        try:
            body = await self._request(
                "POST",
                "/internal/v1/rag-scope/validate",
                RAG_SCOPE_VALIDATE,
                correlation_id,
                payload={
                    "classroom_id": str(classroom_id),
                    "documents": [item.model_dump(mode="json") for item in references],
                },
            )
            result = _RagValidation.model_validate_json(body)
        except ValidationError:
            raise DocumentSourceUnavailable("Document RAG validation response is invalid") from None
        if result.valid != (not result.invalid_documents):
            raise DocumentSourceUnavailable("Document RAG validation response is inconsistent")
        return result.valid
