"""Learning-owned durable AI job transport using scoped Service JWTs."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from learning_service.config import Settings, settings
from learning_service.service_auth import service_auth_config

AI_AUDIENCE = "ai"


class AIJobKind(StrEnum):
    QUESTION_GENERATION = "QUESTION_GENERATION"
    ESSAY_GRADING = "ESSAY_GRADING"


class AIJobState(StrEnum):
    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class AIClientError(Exception):
    pass


class AIClientUnavailable(AIClientError):
    def __init__(self, message: str, *, retry_after_seconds: int | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class AIRequestRejected(AIClientError):
    pass


class AIProtocolError(AIClientError):
    pass


class _AIJobResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_job_id: StrictStr = Field(min_length=1, max_length=200)
    status: AIJobState
    result: dict[str, Any] | None = None
    error_code: StrictStr | None = None


class _AISubmitResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_job_id: StrictStr = Field(min_length=1, max_length=200)


@dataclass(frozen=True)
class AIJobPoll:
    remote_job_id: str
    status: AIJobState
    result: dict[str, Any] | None = None
    error_code: str | None = None
    retry_after_seconds: int | None = None


class LearningAIClient:
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.Client | None = None,
        token_issuer: Callable[..., str] = issue_service_jwt,
    ):
        self.configuration = configuration
        self.token_issuer = token_issuer
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(configuration.ai_timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            auth=cloud_run_iam_auth(
                configuration.cloud_run_iam_auth_enabled,
                [configuration.ai_api_url],
            ),
        )
        self.owns_client = client is None

    @staticmethod
    def _contract(kind: AIJobKind) -> tuple[str, str, str]:
        if kind == AIJobKind.QUESTION_GENERATION:
            return (
                "/internal/v1/question-generation-jobs",
                "ai:question-generation:submit",
                "ai:question-generation:status",
            )
        return (
            "/internal/v1/grading-jobs",
            "ai:grading:submit",
            "ai:grading:status",
        )

    def submit_or_poll(
        self,
        *,
        local_job_id: UUID,
        kind: AIJobKind,
        payload: dict[str, Any],
        remote_job_id: str | None,
        correlation_id: UUID,
    ) -> AIJobPoll:
        origin = self.configuration.ai_api_url
        parsed = urlsplit(origin or "")
        if (
            self.configuration.ai_mode != "http"
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise AIClientUnavailable("Learning AI HTTP client is not configured")
        if self.configuration.service_jwt_identity != "learning":
            raise AIClientUnavailable("Learning Service JWT identity is not configured")
        if not self.configuration.service_jwt_private_key_file:
            raise AIClientUnavailable("Learning Service JWT signing key is not configured")
        path, submit_scope, status_scope = self._contract(kind)
        method = "GET" if remote_job_id else "POST"
        scope = status_scope if remote_job_id else submit_scope
        request_path = f"{path}/{quote(remote_job_id, safe='')}" if remote_job_id else path
        try:
            token = self.token_issuer(
                service_auth_config(self.configuration),
                audience=AI_AUDIENCE,
                scopes={scope},
            )
        except ServiceJwtConfigurationError:
            raise AIClientUnavailable("Learning Service JWT could not be issued") from None
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "X-Correlation-ID": str(correlation_id),
        }
        body = None
        if remote_job_id is None:
            headers["Idempotency-Key"] = str(local_job_id)
            body = {**payload, "job_id": str(local_job_id)}
        try:
            response = self.client.request(
                method,
                f"{origin.rstrip('/')}{request_path}",
                json=body,
                headers=headers,
                timeout=httpx.Timeout(self.configuration.ai_timeout_seconds),
            )
        except httpx.RequestError:
            # A submit may have reached AI. Worker retries preserve local_job_id and idempotency key.
            raise AIClientUnavailable("AI job outcome could not be confirmed") from None
        retry_after = self._retry_after(response.headers.get("Retry-After"))
        if response.status_code in {408, 425, 429} or response.status_code >= 500:
            raise AIClientUnavailable("AI job service is temporarily unavailable", retry_after_seconds=retry_after)
        if response.status_code == 409 and remote_job_id is None:
            raise AIRequestRejected("AI job idempotency payload conflicts")
        if response.status_code in {401, 403}:
            raise AIRequestRejected("AI rejected Learning Service JWT identity or scope")
        expected_status = 200 if remote_job_id else 202
        if response.status_code != expected_status:
            raise AIRequestRejected(f"AI job contract returned HTTP {response.status_code}")
        if response.headers.get("X-Correlation-ID") != str(correlation_id):
            raise AIClientUnavailable("AI job response correlation could not be verified")
        if remote_job_id is None:
            try:
                accepted = _AISubmitResponse.model_validate_json(response.content)
            except (ValidationError, ValueError, TypeError):
                # AI may have accepted the idempotent request even if its ACK is malformed.
                raise AIClientUnavailable("AI job acceptance could not be verified") from None
            return AIJobPoll(remote_job_id=accepted.ai_job_id, status=AIJobState.ACCEPTED)
        try:
            result = _AIJobResponse.model_validate_json(response.content)
        except (ValidationError, ValueError, TypeError):
            raise AIClientUnavailable("AI job response could not be verified") from None
        if result.ai_job_id != remote_job_id:
            raise AIProtocolError("AI remote job identity changed during polling")
        if result.status == AIJobState.SUCCEEDED and result.result is None:
            raise AIProtocolError("AI marked a job succeeded without a result")
        if result.status == AIJobState.FAILED and not result.error_code:
            raise AIProtocolError("AI failure response is missing error_code")
        return AIJobPoll(
            remote_job_id=result.ai_job_id,
            status=result.status,
            result=result.result,
            error_code=result.error_code,
            retry_after_seconds=retry_after,
        )

    @staticmethod
    def _retry_after(value: str | None) -> int | None:
        if not value or not value.isascii() or not value.isdigit():
            return None
        seconds = int(value)
        return min(seconds, 300) if seconds > 0 else None

    def close(self) -> None:
        if self.owns_client:
            self.client.close()
