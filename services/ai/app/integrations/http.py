import asyncio

import httpx
from lumi_service_auth import ServiceJwtError, issue_service_jwt
from pydantic import AnyHttpUrl, BaseModel, SecretStr

from app.common.errors import AppError
from app.common.logging import error_fields, logger
from app.config import Settings
from app.service_auth import service_auth_config


def service_headers(
    settings: Settings,
    correlation_id: str,
    *,
    audience: str,
    scope: str,
) -> dict[str, str]:
    if settings.service_jwt_private_key_file is None:
        key_map = {
            "core": settings.core_service_key,
            "document": settings.document_service_key,
            "learning": settings.learning_service_key,
        }
        return legacy_service_headers(key_map.get(audience), correlation_id)
    if settings.service_jwt_identity != "ai":
        raise AppError(503)
    try:
        token = issue_service_jwt(
            service_auth_config(settings), audience=audience, scopes={scope}
        )
    except ServiceJwtError as exc:
        logger.warning("dependency_unready", extra=error_fields(exc))
        raise AppError(503) from None
    return {
        "Authorization": f"Bearer {token}",
        "X-Correlation-ID": correlation_id,
    }


def legacy_service_headers(key: SecretStr | None, correlation_id: str) -> dict[str, str]:
    if key is None:
        raise AppError(503)
    return {"X-Service-Key": key.get_secret_value(), "X-Correlation-ID": correlation_id}


async def request_model[ResponseModel: BaseModel](
    client: httpx.AsyncClient,
    origin: AnyHttpUrl | None,
    path: str | None,
    model: type[ResponseModel],
    *,
    headers: dict[str, str],
    method: str = "GET",
    params: dict | None = None,
    payload: dict | None = None,
    expected_statuses: tuple[int, ...] = (200,),
    public_core: bool = False,
    preserve_statuses: tuple[int, ...] = (),
    retry_transient: bool = False,
) -> ResponseModel:
    if origin is None or path is None:
        raise AppError(503)
    if type(retry_transient) is not bool:
        raise TypeError("retry_transient must be a boolean")
    for attempt in range(2 if retry_transient else 1):
        try:
            response = await client.request(
                method,
                f"{str(origin).rstrip('/')}{path}",
                headers=headers,
                params=params,
                json=payload,
            )
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            if retry_transient and attempt == 0:
                await asyncio.sleep(0.2)
                continue
            logger.warning("dependency_unready", extra=error_fields(exc))
            raise AppError(503) from None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("dependency_unready", extra=error_fields(exc))
            raise AppError(503) from None
        if response.status_code == 503 and retry_transient and attempt == 0:
            await asyncio.sleep(0.2)
            continue
        if response.status_code in preserve_statuses:
            raise AppError(response.status_code)
        if public_core and response.status_code in (401, 403, 404):
            raise AppError(response.status_code)
        if response.status_code not in expected_statuses:
            raise AppError(503)
        try:
            return model.model_validate_json(response.content)
        except ValueError as exc:
            logger.warning("dependency_unready", extra=error_fields(exc))
            raise AppError(503) from None
    raise AppError(503)
