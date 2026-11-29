"""Document-owned adapter from Settings to the shared Service JWT contract."""

from lumi_service_auth import ServiceAuthConfig

from document_service.config import Settings, settings


def service_auth_config(configuration: Settings = settings) -> ServiceAuthConfig:
    return ServiceAuthConfig(
        service_identity=configuration.service_jwt_identity,
        issuer=configuration.service_jwt_issuer,
        key_id=configuration.service_jwt_key_id,
        private_key_file=(
            str(configuration.service_jwt_private_key_file)
            if configuration.service_jwt_private_key_file
            else None
        ),
        trusted_keys_json=configuration.service_jwt_trusted_keys_json,
        expected_audience=configuration.service_jwt_expected_audience,
        issued_audiences=tuple(configuration.service_jwt_issued_audiences),
        issued_scopes=tuple(configuration.service_jwt_issued_scopes),
        ttl_seconds=configuration.service_jwt_ttl_seconds,
        clock_skew_seconds=configuration.service_jwt_clock_skew_seconds,
    )
