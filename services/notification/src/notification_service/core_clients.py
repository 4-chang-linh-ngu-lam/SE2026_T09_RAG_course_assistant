from math import isfinite
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from notification_service.config import Settings, settings
from notification_service.service_auth import service_auth_config


class CoreClientError(Exception):
    pass


class CoreIdentityUnavailable(CoreClientError):
    pass


class InternalServiceRejected(CoreClientError):
    pass


class CorePrincipal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sub: UUID
    roles: list[StrictStr]
    school_id: UUID | None = None


class _IntrospectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: StrictBool
    sub: UUID | None = None
    roles: list[StrictStr] | None = None
    school_id: UUID | None = None


class CoreIdentityClient:
    def __init__(
        self, configuration: Settings = settings, *, client: httpx.AsyncClient | None = None
    ):
        self.configuration = configuration
        self.client = client

    async def introspect(self, access_token: str, correlation_id: UUID | None = None):
        origin = _http_origin(self.configuration.core_api_url)
        timeout = self.configuration.dependency_timeout_seconds
        if not isfinite(timeout) or timeout <= 0:
            raise CoreIdentityUnavailable("Core identity timeout is invalid")
        try:
            service_token = issue_service_jwt(
                service_auth_config(self.configuration),
                audience="core",
                scopes={"core:auth:introspect"},
            )
        except ServiceJwtConfigurationError:
            raise CoreIdentityUnavailable("Core identity client is not configured") from None
        correlation_id = correlation_id or uuid4()
        headers = {
            "Authorization": f"Bearer {service_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
        }
        try:
            if self.client is None:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(timeout),
                    follow_redirects=False,
                    trust_env=False,
                    auth=cloud_run_iam_auth(
                        self.configuration.cloud_run_iam_auth_enabled,
                        [self.configuration.core_api_url],
                    ),
                ) as client:
                    response = await client.post(
                        f"{origin}/internal/v1/auth/introspect",
                        json={"access_token": access_token},
                        headers=headers,
                    )
            else:
                response = await self.client.post(
                    f"{origin}/internal/v1/auth/introspect",
                    json={"access_token": access_token},
                    headers=headers,
                    timeout=httpx.Timeout(timeout),
                    follow_redirects=False,
                )
        except httpx.RequestError:
            raise CoreIdentityUnavailable("Core identity could not be verified") from None
        if response.status_code != 200 or response.headers.get("X-Correlation-ID") != str(
            correlation_id
        ):
            raise CoreIdentityUnavailable("Core identity could not be verified")
        try:
            result = _IntrospectionResponse.model_validate_json(response.content)
        except (ValidationError, ValueError, TypeError):
            raise CoreIdentityUnavailable("Core identity response is invalid") from None
        if not result.active:
            if any(value is not None for value in (result.sub, result.roles, result.school_id)):
                raise CoreIdentityUnavailable("Inactive Core identity response is inconsistent")
            return None
        if result.sub is None or result.roles is None:
            raise CoreIdentityUnavailable("Active Core identity response is incomplete")
        return CorePrincipal(sub=result.sub, roles=result.roles, school_id=result.school_id)


class InternalServiceClient:
    """Service-JWT transport for Core and Learning recipient-resolution APIs."""

    def __init__(
        self,
        configuration: Settings = settings,
        *,
        audience: str,
        scope: str,
        base_url: str,
        client: httpx.Client | None = None,
    ):
        self.configuration = configuration
        self.audience = audience
        self.scope = scope
        self.base_url = _http_origin(base_url)
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(configuration.dependency_timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            auth=cloud_run_iam_auth(configuration.cloud_run_iam_auth_enabled, [self.base_url]),
        )
        self.owns_client = client is None

    def post(self, path: str, payload: dict, correlation_id: UUID) -> dict:
        try:
            token = issue_service_jwt(
                service_auth_config(self.configuration),
                audience=self.audience,
                scopes={self.scope},
            )
        except ServiceJwtConfigurationError:
            raise CoreIdentityUnavailable(
                "Internal service credentials are not configured"
            ) from None
        try:
            response = self.client.post(
                f"{self.base_url}{path}",
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Correlation-ID": str(correlation_id),
                    "X-Request-ID": str(correlation_id),
                },
            )
        except httpx.RequestError:
            raise CoreIdentityUnavailable("Internal dependency could not be reached") from None
        if response.status_code in {408, 425, 429} or response.status_code >= 500:
            raise CoreIdentityUnavailable("Internal dependency is temporarily unavailable")
        if 400 <= response.status_code < 500:
            raise InternalServiceRejected("Internal service rejected the request")
        if response.status_code != 200 or response.headers.get("X-Correlation-ID") != str(
            correlation_id
        ):
            raise CoreIdentityUnavailable(
                "Internal dependency did not provide a verifiable response"
            )
        try:
            result = response.json()
        except ValueError:
            raise CoreIdentityUnavailable("Internal dependency response is invalid") from None
        if not isinstance(result, dict):
            raise CoreIdentityUnavailable("Internal dependency response is invalid")
        return result

    def close(self) -> None:
        if self.owns_client:
            self.client.close()


def _http_origin(value: str | None) -> str:
    try:
        parsed = urlsplit(value or "")
        port = parsed.port
    except ValueError:
        raise CoreIdentityUnavailable("Service URL is invalid") from None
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
        raise CoreIdentityUnavailable("Service URL is invalid")
    return f"{parsed.scheme}://{parsed.netloc}"
