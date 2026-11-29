import math
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from document_service.upload_policy import DEFAULT_UPLOAD_MAX_SIZE_BYTES


class Settings(BaseSettings):
    database_url: SecretStr | None = None
    database_admin_url: SecretStr | None = None
    database_name: str = "lumi_document"
    database_user: str = "lumi_document"
    database_password: SecretStr | None = None
    allow_local_database_provisioning: bool = False
    test_database_disposable: bool = False
    database_connect_timeout_seconds: int = Field(default=3, gt=0)
    database_pool_timeout_seconds: int = Field(default=3, gt=0)
    database_pool_size: int = Field(default=5, gt=0)
    database_max_overflow: int = Field(default=5, ge=0)
    storage_root: Path = Path("/var/lib/lumi-document/files")
    service_jwt_identity: str | None = "document"
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: Path | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str | None = "document"
    service_jwt_issued_audiences: list[str] = Field(default_factory=lambda: ["core"])
    service_jwt_issued_scopes: list[str] = Field(default_factory=lambda: ["core:check_access"])
    service_jwt_ttl_seconds: int = Field(default=300, gt=0, le=300)
    service_jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=30)
    core_api_url: str | None = None
    core_authorization_timeout_seconds: float | None = Field(default=None, gt=0)
    max_upload_size_bytes: int = Field(default=DEFAULT_UPLOAD_MAX_SIZE_BYTES, gt=0)

    model_config = SettingsConfigDict(
        env_prefix="DOCUMENT_",
        env_file=".env",
        extra="ignore",
    )

    @field_validator("database_url", "database_admin_url")
    @classmethod
    def require_postgresql_psycopg(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        parsed = make_url(value.get_secret_value())
        if parsed.drivername != "postgresql+psycopg":
            raise ValueError("Document database URLs must use postgresql+psycopg")
        return value

    @field_validator("core_api_url")
    @classmethod
    def require_core_api_origin(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        try:
            port = parsed.port
        except ValueError as error:
            raise ValueError("DOCUMENT_CORE_API_URL must be an HTTP origin") from error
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
            raise ValueError("DOCUMENT_CORE_API_URL must be an HTTP origin")
        return f"{parsed.scheme}://{parsed.netloc}"

    @field_validator(
        "service_jwt_issuer",
        "service_jwt_key_id",
        "service_jwt_private_key_file",
        "service_jwt_trusted_keys_json",
        "service_jwt_expected_audience",
        "core_authorization_timeout_seconds",
        mode="before",
    )
    @classmethod
    def blank_optional_auth_setting_is_unconfigured(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("core_authorization_timeout_seconds")
    @classmethod
    def require_finite_core_timeout(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError("Core authorization timeout must be a finite positive number")
        return value


settings = Settings()
