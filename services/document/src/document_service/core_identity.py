"""Transport adapter for Core's live User JWT/session introspection endpoint."""

from math import isfinite
from uuid import UUID, uuid4

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from document_service.config import Settings, settings
from document_service.service_auth import service_auth_config

CORE_IDENTITY_SCOPE = "core:auth:introspect"
CORE_IDENTITY_AUDIENCE = "core"


class CoreIdentityError(Exception):
    """Base class for safe Core identity adapter failures."""


class CoreIdentityConfigurationError(CoreIdentityError):
    """The Document service cannot authenticate or address Core."""


class CoreIdentityUnavailable(CoreIdentityError):
    """Core could not verify the presented user credential."""


class CoreIdentityProtocolError(CoreIdentityError):
    """Core returned a response outside the accepted introspection contract."""


class CoreUserPrincipal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sub: UUID
    roles: list[StrictStr]
    school_id: UUID | None


class _IntrospectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: StrictBool
    sub: UUID | None = None
    roles: list[StrictStr] | None = None
    school_id: UUID | None = None


class CoreIdentityClient:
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

    async def introspect(
        self,
        access_token: str,
        *,
        correlation_id: UUID | None = None,
    ) -> CoreUserPrincipal | None:
        origin = self._core_origin(self._configuration.core_api_url)
        timeout = self._configuration.core_authorization_timeout_seconds
        if timeout is None or not isfinite(timeout) or timeout <= 0:
            raise CoreIdentityConfigurationError("Core identity timeout is not configured")
        if self._configuration.service_jwt_identity != "document":
            raise CoreIdentityConfigurationError("Document Service JWT identity is not configured")
        correlation_id = correlation_id or uuid4()
        try:
            service_token = issue_service_jwt(
                service_auth_config(self._configuration),
                audience=CORE_IDENTITY_AUDIENCE,
                scopes={CORE_IDENTITY_SCOPE},
            )
        except ServiceJwtConfigurationError:
            raise CoreIdentityConfigurationError(
                "Core identity credentials are not configured"
            ) from None

        headers = {
            "Authorization": f"Bearer {service_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
        }
        try:
            if self._client is not None:
                response = await self._client.post(
                    f"{origin}/internal/v1/auth/introspect",
                    json={"access_token": access_token},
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
                        [self._configuration.core_api_url],
                    ),
                ) as client:
                    response = await client.post(
                        f"{origin}/internal/v1/auth/introspect",
                        json={"access_token": access_token},
                        headers=headers,
                    )
        except httpx.RequestError:
            raise CoreIdentityUnavailable("Core identity could not be verified") from None

        if response.status_code != 200:
            if response.status_code in {401, 403}:
                raise CoreIdentityConfigurationError("Core rejected the Document service identity")
            raise CoreIdentityUnavailable("Core identity could not be verified")
        if response.headers.get("X-Correlation-ID") != str(correlation_id):
            raise CoreIdentityProtocolError("Core identity response is not correlated")
        try:
            result = _IntrospectionResponse.model_validate_json(response.content)
        except (ValidationError, ValueError, TypeError):
            raise CoreIdentityProtocolError("Core identity response is invalid") from None
        if not result.active:
            if any(value is not None for value in (result.sub, result.roles, result.school_id)):
                raise CoreIdentityProtocolError(
                    "Inactive Core identity response contains a principal"
                )
            return None
        if result.sub is None or result.roles is None:
            raise CoreIdentityProtocolError("Active Core identity response is incomplete")
        return CoreUserPrincipal(sub=result.sub, roles=result.roles, school_id=result.school_id)

    @staticmethod
    def _core_origin(value: str | None) -> str:
        if not value:
            raise CoreIdentityConfigurationError("Core identity is not configured")
        parsed = httpx.URL(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.host
            or parsed.userinfo
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise CoreIdentityConfigurationError("Core identity is not configured")
        return str(parsed.copy_with(path="", query=None, fragment=None)).rstrip("/")
