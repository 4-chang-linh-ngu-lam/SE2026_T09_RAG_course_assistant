"""Learning adapters for Core identity and class authorization contracts."""

from math import isfinite
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr, ValidationError

from learning_service.config import Settings, settings
from learning_service.service_auth import service_auth_config


class CoreClientError(Exception):
    pass


class CoreClientUnavailable(CoreClientError):
    pass


class CorePrincipal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sub: UUID
    roles: list[StrictStr]
    school_id: UUID | None = None


class _IdentityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: StrictBool
    sub: UUID | None = None
    roles: list[StrictStr] | None = None
    school_id: UUID | None = None


class _ClassGradeResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    school_id: UUID
    grade_level: StrictInt


class _SchoolClassIdsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_ids: list[UUID]


class CoreIdentityClient:
    def __init__(self, configuration: Settings = settings, client: httpx.AsyncClient | None = None):
        self.configuration, self.client = configuration, client

    async def introspect(self, access_token: str, correlation_id: UUID | None = None):
        response = await self._post(
            "/internal/v1/auth/introspect",
            {"access_token": access_token},
            "core:auth:introspect",
            correlation_id,
        )
        try:
            result = _IdentityResponse.model_validate_json(response.content)
            if not result.active:
                if any(value is not None for value in (result.sub, result.roles, result.school_id)):
                    raise ValueError
                return None
            if result.sub is None or result.roles is None:
                raise ValueError
            return CorePrincipal(sub=result.sub, roles=result.roles, school_id=result.school_id)
        except (ValueError, TypeError, ValidationError):
            raise CoreClientUnavailable("Core identity response is invalid") from None

    async def _post(self, path: str, body: dict, scope: str, correlation_id: UUID | None):
        value = self.configuration.core_api_url
        parsed = urlsplit(value or "")
        timeout = self.configuration.core_timeout_seconds
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not isfinite(timeout)
            or timeout <= 0
        ):
            raise CoreClientUnavailable("Core client is not configured")
        if self.configuration.service_jwt_identity != "learning":
            raise CoreClientUnavailable("Learning Service JWT identity is not configured")
        try:
            token = issue_service_jwt(
                service_auth_config(self.configuration), audience="core", scopes={scope}
            )
        except ServiceJwtConfigurationError:
            raise CoreClientUnavailable("Learning service identity is not configured") from None
        cid = correlation_id or uuid4()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Correlation-ID": str(cid),
            "X-Request-ID": str(cid),
        }
        try:
            if self.client:
                response = await self.client.post(
                    f"{parsed.scheme}://{parsed.netloc}{path}",
                    json=body,
                    headers=headers,
                    timeout=httpx.Timeout(timeout),
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(timeout), follow_redirects=False, trust_env=False,
                    auth=cloud_run_iam_auth(
                        self.configuration.cloud_run_iam_auth_enabled,
                        [self.configuration.core_api_url],
                    ),
                ) as client:
                    response = await client.post(
                        f"{parsed.scheme}://{parsed.netloc}{path}", json=body, headers=headers
                    )
        except httpx.RequestError:
            raise CoreClientUnavailable("Core could not be reached") from None
        if response.status_code != 200 or response.headers.get("X-Correlation-ID") != str(cid):
            raise CoreClientUnavailable("Core returned no verifiable decision")
        return response


class CoreAuthorizationClient(CoreIdentityClient):
    async def classroom_grade(
        self,
        classroom_id: UUID,
        user: CorePrincipal,
        access_token: str,
        correlation_id: UUID | None = None,
    ) -> int:
        value = self.configuration.core_api_url
        parsed = urlsplit(value or "")
        timeout = self.configuration.core_timeout_seconds
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not isfinite(timeout)
            or timeout <= 0
        ):
            raise CoreClientUnavailable("Core class lookup is not configured")
        cid = correlation_id or uuid4()
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "X-Correlation-ID": str(cid),
            "X-Request-ID": str(cid),
        }
        origin = f"{parsed.scheme}://{parsed.netloc}"
        try:
            if self.client:
                response = await self.client.get(
                    f"{origin}/api/v1/classes/{classroom_id}",
                    headers=headers,
                    timeout=httpx.Timeout(timeout),
                    follow_redirects=False,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(timeout), follow_redirects=False, trust_env=False,
                    auth=cloud_run_iam_auth(
                        self.configuration.cloud_run_iam_auth_enabled,
                        [self.configuration.core_api_url],
                    ),
                ) as client:
                    response = await client.get(
                        f"{origin}/api/v1/classes/{classroom_id}", headers=headers
                    )
        except httpx.RequestError:
            raise CoreClientUnavailable("Core class information could not be verified") from None
        if response.status_code != 200 or response.headers.get("X-Correlation-ID") != str(cid):
            raise CoreClientUnavailable("Core class information could not be verified")
        try:
            result = _ClassGradeResponse.model_validate_json(response.content)
        except (ValueError, TypeError, ValidationError):
            raise CoreClientUnavailable("Core class information is invalid") from None
        if result.id != classroom_id or (user.school_id is not None and result.school_id != user.school_id):
            raise CoreClientUnavailable("Core class identity did not match")
        if not 6 <= result.grade_level <= 12:
            raise CoreClientUnavailable("Core class grade is not supported")
        return result.grade_level

    async def check(
        self, user_id: UUID, classroom_id: UUID, action: str, correlation_id: UUID | None = None
    ) -> bool:
        response = await self._post(
            "/internal/v1/authorization/check",
            {
                "user_id": str(user_id),
                "resource_type": "class",
                "resource_id": str(classroom_id),
                "action": action,
            },
            "core:check_access",
            correlation_id,
        )
        try:
            payload = response.json()
            if set(payload) != {"allowed"} or not isinstance(payload["allowed"], bool):
                raise ValueError
            return payload["allowed"]
        except (ValueError, TypeError):
            raise CoreClientUnavailable("Core authorization response is invalid") from None

    async def school_class_ids(
        self,
        admin_user_id: UUID,
        school_id: UUID,
        correlation_id: UUID | None = None,
    ) -> list[UUID]:
        response = await self._post(
            "/internal/v1/analytics/school-class-ids",
            {"admin_user_id": str(admin_user_id), "school_id": str(school_id)},
            "core:analytics:school-class-ids:read",
            correlation_id,
        )
        try:
            result = _SchoolClassIdsResponse.model_validate_json(response.content)
            if len(result.class_ids) != len(set(result.class_ids)):
                raise ValueError
            return result.class_ids
        except (ValueError, TypeError, ValidationError):
            raise CoreClientUnavailable("Core school class scope response is invalid") from None
