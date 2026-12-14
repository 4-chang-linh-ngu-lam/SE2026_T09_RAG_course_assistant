from lumi_service_auth import ServiceAuthConfig, ServiceJwtError, issue_service_jwt

from app.common.errors import AppError
from app.config import Settings


def service_auth_config(settings: Settings) -> ServiceAuthConfig:
    private_key_file = settings.service_jwt_private_key_file
    return ServiceAuthConfig(
        service_identity=settings.service_jwt_identity,
        issuer=settings.service_jwt_issuer,
        key_id=settings.service_jwt_key_id,
        private_key_file=str(private_key_file) if private_key_file else None,
        trusted_keys_json=settings.service_jwt_trusted_keys_json,
        expected_audience=settings.service_jwt_expected_audience,
        issued_audiences=tuple(settings.service_jwt_issued_audiences),
        issued_scopes=tuple(settings.service_jwt_issued_scopes),
        ttl_seconds=settings.service_jwt_ttl_seconds,
        clock_skew_seconds=settings.service_jwt_clock_skew_seconds,
    )


def service_jwt_headers(
    settings: Settings, *, audience: str, scopes: set[str], correlation_id: str
) -> dict[str, str]:
    try:
        token = issue_service_jwt(
            service_auth_config(settings), audience=audience, scopes=scopes
        )
    except ServiceJwtError as exc:
        raise AppError(503) from exc
    return {
        "Authorization": f"Bearer {token}",
        "X-Correlation-ID": correlation_id,
    }
