"""Transport-only client for the accepted CORE-T03 class authorization contract."""

from math import isfinite
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt

from document_service.config import Settings, settings
from document_service.contracts.dto import (
    CoreAuthorizationCheckRequest,
    CoreAuthorizationCheckResponse,
    DocumentAuthorizationAction,
)
from document_service.service_auth import service_auth_config

CORE_AUTHORIZATION_SCOPE = "core:check_access"
CORE_AUTHORIZATION_AUDIENCE = "core"


class CoreAuthorizationError(Exception):
    """Base class for safe Core authorization adapter failures."""


class CoreAuthorizationConfigurationError(CoreAuthorizationError):
    """The local Core or Service JWT client configuration is unavailable."""


class CoreAuthorizationUnavailable(CoreAuthorizationError):
    """Core could not provide an authorization decision."""


class CoreAuthorizationProtocolError(CoreAuthorizationError):
    """Core returned a response outside the accepted contract."""


def _core_origin(value: str | None) -> str:
    if not value:
        raise CoreAuthorizationConfigurationError("Core authorization is not configured")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise CoreAuthorizationConfigurationError("Core authorization is not configured") from None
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
        raise CoreAuthorizationConfigurationError("Core authorization is not configured")
    return f"{parsed.scheme}://{parsed.netloc}"


class CoreAuthorizationClient:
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

    async def check_class_action(
        self,
        *,
        user_id: UUID,
        classroom_id: UUID,
        action: DocumentAuthorizationAction,
        correlation_id: UUID | None = None,
    ) -> bool:
        origin = _core_origin(self._configuration.core_api_url)
        timeout_seconds = self._configuration.core_authorization_timeout_seconds
        if timeout_seconds is None:
            raise CoreAuthorizationConfigurationError(
                "Core authorization timeout is not configured"
            )
        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise CoreAuthorizationConfigurationError(
                "Core authorization timeout is not configured"
            )
        if self._configuration.service_jwt_identity != "document":
            raise CoreAuthorizationConfigurationError(
                "Document Service JWT identity is not configured"
            )

        if correlation_id is not None and not isinstance(correlation_id, UUID):
            raise ValueError("correlation_id must be a UUID")
        correlation_id = correlation_id or uuid4()
        try:
            token = issue_service_jwt(
                service_auth_config(self._configuration),
                audience=CORE_AUTHORIZATION_AUDIENCE,
                scopes={CORE_AUTHORIZATION_SCOPE},
            )
        except ServiceJwtConfigurationError:
            raise CoreAuthorizationConfigurationError(
                "Core authorization credentials are not configured"
            ) from None

        body = CoreAuthorizationCheckRequest(
            user_id=user_id,
            resource_type="class",
            resource_id=classroom_id,
            action=action,
        ).model_dump(mode="json")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            # Core's X-Correlation-ID is canonical; X-Request-ID remains a compatibility alias.
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
        }
        try:
            if self._client is not None:
                response = await self._client.post(
                    f"{origin}/internal/v1/authorization/check",
                    json=body,
                    headers=headers,
                    timeout=httpx.Timeout(timeout_seconds),
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(timeout_seconds),
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    auth=cloud_run_iam_auth(
                        self._configuration.cloud_run_iam_auth_enabled,
                        [self._configuration.core_api_url],
                    ),
                ) as client:
                    response = await client.post(
                        f"{origin}/internal/v1/authorization/check",
                        json=body,
                        headers=headers,
                    )
        except httpx.RequestError:
            raise CoreAuthorizationUnavailable("Core authorization could not be verified") from None

        if response.status_code != 200:
            raise CoreAuthorizationUnavailable("Core authorization could not be verified")
        if response.headers.get("X-Correlation-ID") != str(correlation_id):
            raise CoreAuthorizationProtocolError("Core authorization response is not correlated")
        try:
            decision = CoreAuthorizationCheckResponse.model_validate_json(response.content)
        except (ValueError, TypeError):
            raise CoreAuthorizationProtocolError("Core authorization response is invalid") from None
        return decision.allowed


def supported_document_actions() -> frozenset[str]:
    return frozenset(action.value for action in DocumentAuthorizationAction)
