from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from document_service.config import Settings, settings
from document_service.service_auth import service_auth_config

AI_AUDIENCE = "ai"
AI_INGESTION_SUBMIT_SCOPE = "ai:ingestion:submit"
AI_INGESTION_STATUS_SCOPE = "ai:ingestion:status"


class AIJobStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class IngestionRequest:
    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    idempotency_key: str
    correlation_id: UUID


@dataclass(frozen=True)
class AIJobResult:
    remote_job_id: str
    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    status: AIJobStatus
    index_ref: str | None = None
    index_ready: bool = False
    error_code: str | None = None
    retry_after_seconds: int | None = None


class AIClientError(Exception):
    """Base class for safe AI dependency failures."""


class AIConfigurationError(AIClientError):
    pass


class AIUnavailable(AIClientError):
    """A timeout or dependency outage; the remote outcome may be unknown."""

    def __init__(self, message: str, *, retry_after_seconds: int | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class AIProtocolError(AIClientError):
    """The remote response could not be trusted or did not match the request."""


class AIIdempotencyConflict(AIClientError):
    """AI rejected reuse of an idempotency key with conflicting request data."""


class AIRequestRejected(AIClientError):
    """AI confirmed that this ingestion request cannot be accepted."""


class AIClient:
    async def submit_ingestion(self, request: IngestionRequest) -> AIJobResult:
        raise NotImplementedError

    async def poll_ingestion(self, request: IngestionRequest, remote_job_id: str) -> AIJobResult:
        raise NotImplementedError


class _AIJobResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: StrictStr
    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    status: AIJobStatus
    index_ref: StrictStr | None = None
    index_ready: StrictBool = False
    error_code: StrictStr | None = None


class HttpAIClient(AIClient):
    """Document-side adapter for the proposed AI HTTP contract; no retries or caching."""

    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if client is not None and transport is not None:
            raise ValueError("Provide an HTTP client or a test transport, not both")
        self._configuration = configuration
        self._client = client
        self._transport = transport

    async def submit_ingestion(self, request: IngestionRequest) -> AIJobResult:
        return await self._request(
            request,
            method="POST",
            path="/internal/v1/ingestion-jobs",
            scope=AI_INGESTION_SUBMIT_SCOPE,
            json_body={
                "local_job_id": str(request.local_job_id),
                "document_id": str(request.document_id),
                "version_id": str(request.version_id),
                "file_url": self._file_url(request),
                "file_headers": {"X-Ingestion-Job-ID": str(request.local_job_id)},
            },
            # The AI contract keys remote submissions by the persistent local job UUID;
            # Document keeps its own richer key for its local retry/deduplication rules.
            idempotency_key=str(request.local_job_id),
            expected_remote_job_id=None,
        )

    async def poll_ingestion(self, request: IngestionRequest, remote_job_id: str) -> AIJobResult:
        if not remote_job_id or len(remote_job_id) > 512:
            raise AIProtocolError("AI job identity is invalid")
        return await self._request(
            request,
            method="GET",
            path=f"/internal/v1/ingestion-jobs/{quote(remote_job_id, safe='')}?local_job_id={request.local_job_id}",
            scope=AI_INGESTION_STATUS_SCOPE,
            json_body=None,
            idempotency_key=None,
            expected_remote_job_id=remote_job_id,
        )

    async def _request(
        self,
        request: IngestionRequest,
        *,
        method: str,
        path: str,
        scope: str,
        json_body: dict[str, str] | None,
        idempotency_key: str | None,
        expected_remote_job_id: str | None,
    ) -> AIJobResult:
        origin = self._ai_origin(self._configuration.ai_api_url)
        timeout = self._configuration.ai_timeout_seconds
        if self._configuration.service_jwt_identity != "document":
            raise AIConfigurationError("Document Service JWT identity is not configured")
        if not self._configuration.service_jwt_private_key_file:
            raise AIConfigurationError("Document Service JWT signing key is not configured")
        try:
            service_token = issue_service_jwt(
                service_auth_config(self._configuration),
                audience=AI_AUDIENCE,
                scopes={scope},
            )
        except ServiceJwtConfigurationError:
            raise AIConfigurationError("AI Service JWT credentials are not configured") from None

        headers = {
            "Authorization": f"Bearer {service_token}",
            "Accept": "application/json",
            "X-Correlation-ID": str(request.correlation_id),
            "X-Request-ID": str(request.correlation_id),
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        try:
            if self._client is not None:
                response = await self._client.request(
                    method,
                    f"{origin}{path}",
                    json=json_body,
                    headers=headers,
                    timeout=httpx.Timeout(timeout),
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(timeout),
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    auth=cloud_run_iam_auth(
                        self._configuration.cloud_run_iam_auth_enabled,
                        [self._configuration.ai_api_url],
                    ),
                ) as client:
                    response = await client.request(
                        method,
                        f"{origin}{path}",
                        json=json_body,
                        headers=headers,
                    )
        except httpx.RequestError:
            raise AIUnavailable("AI service could not be reached") from None

        retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
        if response.status_code == 409 and method == "POST":
            raise AIIdempotencyConflict("AI rejected the ingestion idempotency key")
        if response.status_code == 429 or response.status_code >= 500:
            raise AIUnavailable(
                "AI service is temporarily unavailable", retry_after_seconds=retry_after
            )
        if response.status_code in {401, 403}:
            raise AIConfigurationError("AI rejected the Document service identity")
        if response.status_code in {400, 415, 422} and method == "POST":
            raise AIRequestRejected("AI rejected the ingestion request")
        accepted_statuses = {200} if method == "GET" else {200, 201, 202}
        if response.status_code not in accepted_statuses:
            raise AIProtocolError("AI service rejected the proposed ingestion contract")
        if response.headers.get("X-Correlation-ID") != str(request.correlation_id):
            raise AIProtocolError("AI response is not correlated")
        try:
            payload = _AIJobResponse.model_validate_json(response.content)
        except (ValidationError, ValueError, TypeError):
            # A successful submit may have been accepted even when its reply is malformed.
            raise AIUnavailable("AI response could not be verified") from None
        if (
            payload.local_job_id != request.local_job_id
            or payload.document_id != request.document_id
            or payload.version_id != request.version_id
            or (expected_remote_job_id is not None and payload.job_id != expected_remote_job_id)
        ):
            raise AIProtocolError("AI response identity does not match the request")
        if payload.status == AIJobStatus.SUCCEEDED and (
            not payload.index_ready or not _valid_index_ref(payload.index_ref)
        ):
            raise AIProtocolError("AI reported success without a ready index reference")
        if payload.status == AIJobStatus.FAILED and not payload.error_code:
            raise AIProtocolError("AI failure response is missing a safe error code")
        return AIJobResult(
            remote_job_id=payload.job_id,
            local_job_id=payload.local_job_id,
            document_id=payload.document_id,
            version_id=payload.version_id,
            status=payload.status,
            index_ref=payload.index_ref,
            index_ready=payload.index_ready,
            error_code=payload.error_code,
            retry_after_seconds=retry_after,
        )

    def _file_url(self, request: IngestionRequest) -> str:
        origin = self._ai_origin(self._configuration.document_internal_url)
        return f"{origin}/internal/v1/versions/{request.version_id}/file"

    @staticmethod
    def _ai_origin(value: str | None) -> str:
        if not value:
            raise AIConfigurationError("AI service URL is not configured")
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError:
            raise AIConfigurationError("AI service URL is invalid") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or (port is not None and not 1 <= port <= 65535)
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise AIConfigurationError("AI service URL is invalid")
        return f"{parsed.scheme}://{parsed.netloc}"


class MockAIClient(AIClient):
    """Deterministic in-memory AI double for isolated Development/Testing only."""

    def __init__(self):
        self._requests: dict[str, IngestionRequest] = {}
        self._jobs: dict[str, AIJobResult] = {}
        self.submit_behaviors: deque[AIJobResult | Exception] = deque()
        self.poll_behaviors: deque[AIJobResult | Exception] = deque()
        self.drop_submit_response_once = False

    async def submit_ingestion(self, request: IngestionRequest) -> AIJobResult:
        previous = self._requests.get(request.idempotency_key)
        if previous is not None:
            if (
                previous.document_id != request.document_id
                or previous.version_id != request.version_id
                or previous.local_job_id != request.local_job_id
            ):
                raise AIIdempotencyConflict("Mock AI idempotency payload conflicts")
            return self._jobs[str(previous.local_job_id)]
        behavior = self.submit_behaviors.popleft() if self.submit_behaviors else None
        if isinstance(behavior, Exception):
            raise behavior
        self._requests[request.idempotency_key] = request
        if isinstance(behavior, AIJobResult):
            result = behavior
        else:
            result = AIJobResult(
                remote_job_id=f"mock-{request.local_job_id}",
                local_job_id=request.local_job_id,
                document_id=request.document_id,
                version_id=request.version_id,
                status=AIJobStatus.PROCESSING,
            )
        self._jobs[str(request.local_job_id)] = result
        if self.drop_submit_response_once:
            self.drop_submit_response_once = False
            raise AIUnavailable("Mock AI lost the accepted response")
        return result

    async def poll_ingestion(self, request: IngestionRequest, remote_job_id: str) -> AIJobResult:
        if not self.poll_behaviors:
            current = self._jobs.get(str(request.local_job_id))
            if current is None or current.remote_job_id != remote_job_id:
                raise AIProtocolError("Mock AI job was not found")
            if current.status in {AIJobStatus.ACCEPTED, AIJobStatus.PROCESSING}:
                current = AIJobResult(
                    remote_job_id=current.remote_job_id,
                    local_job_id=current.local_job_id,
                    document_id=current.document_id,
                    version_id=current.version_id,
                    status=AIJobStatus.SUCCEEDED,
                    index_ref=f"mock-index-{current.version_id}",
                    index_ready=True,
                )
                self._jobs[str(request.local_job_id)] = current
            return current
        behavior = self.poll_behaviors.popleft()
        if isinstance(behavior, Exception):
            raise behavior
        self._jobs[str(request.local_job_id)] = behavior
        return behavior


def _retry_after_seconds(value: str | None) -> int | None:
    if value is None or not value.isascii() or not value.isdigit():
        return None
    return min(int(value), 300)


def _valid_index_ref(value: str | None) -> bool:
    return (
        bool(value)
        and len(value) <= 512
        and all(character.isprintable() and character not in "\r\n\x7f" for character in value)
    )
