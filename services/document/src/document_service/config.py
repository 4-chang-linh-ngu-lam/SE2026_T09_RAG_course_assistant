import math
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from document_service.upload_policy import (
    DEFAULT_OOXML_MAX_COMPRESSION_RATIO,
    DEFAULT_OOXML_MAX_ENTRIES,
    DEFAULT_OOXML_MAX_ENTRY_BYTES,
    DEFAULT_OOXML_MAX_UNCOMPRESSED_BYTES,
    DEFAULT_UPLOAD_MAX_SIZE_BYTES,
)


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
    storage_backend: Literal["local", "gcs"] = "local"
    storage_root: Path = Path("/var/lib/lumi-document/files")
    gcs_bucket_name: str | None = None
    gcs_prefix: str = ""
    service_jwt_identity: str | None = "document"
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: Path | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str | None = "document"
    service_jwt_issued_audiences: list[str] = Field(default_factory=lambda: ["core", "ai"])
    service_jwt_issued_scopes: list[str] = Field(
        default_factory=lambda: [
            "core:check_access",
            "core:auth:introspect",
            "ai:ingestion:submit",
            "ai:ingestion:status",
        ]
    )
    service_jwt_ttl_seconds: int = Field(default=300, gt=0, le=300)
    service_jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=30)
    cloud_run_iam_auth_enabled: bool = False
    cloud_tasks_dispatch_enabled: bool = False
    cloud_tasks_project: str = ""
    cloud_tasks_region: str = ""
    cloud_tasks_queue: str = ""
    cloud_tasks_worker_job: str = ""
    cloud_tasks_invoker_service_account: str = ""
    core_api_url: str | None = None
    core_authorization_timeout_seconds: float | None = Field(default=None, gt=0)
    max_upload_size_bytes: int = Field(default=DEFAULT_UPLOAD_MAX_SIZE_BYTES, gt=0)
    max_upload_request_overhead_bytes: int = Field(default=1_048_576, gt=0)
    max_ooxml_entries: int = Field(default=DEFAULT_OOXML_MAX_ENTRIES, gt=0)
    max_ooxml_uncompressed_bytes: int = Field(default=DEFAULT_OOXML_MAX_UNCOMPRESSED_BYTES, gt=0)
    max_ooxml_entry_bytes: int = Field(default=DEFAULT_OOXML_MAX_ENTRY_BYTES, gt=0)
    max_ooxml_compression_ratio: int = Field(default=DEFAULT_OOXML_MAX_COMPRESSION_RATIO, gt=0)
    malware_scanner_host: str | None = None
    malware_scanner_mode: Literal["clamd", "on_demand"] = "clamd"
    malware_scanner_executable: str = "clamscan"
    malware_scanner_signatures: Path = Path("/var/lib/clamav")
    malware_signatures_bucket: str | None = None
    malware_signatures_prefix: str = "lumi-mvp/clamav/signatures"
    malware_signatures_max_age_seconds: int = Field(default=259200, ge=3600, le=604800)
    malware_scanner_port: int = Field(default=3310, ge=1, le=65535)
    malware_scanner_connect_timeout_seconds: float = Field(default=3, gt=0, le=30)
    malware_scanner_read_timeout_seconds: float = Field(default=180, gt=0, le=600)
    environment: Literal["development", "testing", "production"] = "production"
    ai_mode: Literal["disabled", "http", "mock"] = "disabled"
    ai_api_url: str | None = None
    document_internal_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "DOCUMENT_INTERNAL_URL",
            "DOCUMENT_DOCUMENT_INTERNAL_URL",
        ),
    )
    ai_timeout_seconds: float = Field(default=10, gt=0)
    worker_lease_seconds: int = Field(default=180, gt=0)
    worker_max_concurrency: int = Field(default=1, ge=1, le=8)
    worker_poll_min_seconds: int = Field(default=3, gt=0)
    worker_poll_max_seconds: int = Field(default=30, gt=0, le=3600)
    worker_backoff_min_seconds: int = Field(default=5, gt=0)
    worker_backoff_max_seconds: int = Field(default=300, gt=0, le=86400)
    worker_circuit_failure_threshold: int = Field(default=5, gt=0)
    worker_circuit_window_seconds: int = Field(default=30, gt=0)
    worker_circuit_cooldown_seconds: int = Field(default=30, gt=0)
    worker_upload_recovery_interval_seconds: int = Field(default=30, gt=0)
    worker_upload_recovery_grace_seconds: int = Field(default=300, gt=0)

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

    @field_validator("ai_api_url", "document_internal_url")
    @classmethod
    def require_ai_origins(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        try:
            port = parsed.port
        except ValueError as error:
            raise ValueError("AI service URLs must be HTTP origins") from error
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
            raise ValueError("AI service URLs must be HTTP origins")
        return f"{parsed.scheme}://{parsed.netloc}"

    @field_validator(
        "service_jwt_issuer",
        "service_jwt_key_id",
        "service_jwt_private_key_file",
        "service_jwt_trusted_keys_json",
        "service_jwt_expected_audience",
        "core_authorization_timeout_seconds",
        "ai_timeout_seconds",
        "malware_scanner_host",
        mode="before",
    )
    @classmethod
    def blank_optional_auth_setting_is_unconfigured(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("malware_scanner_host")
    @classmethod
    def validate_scanner_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        host = value.strip()
        if not host or any(character in host for character in "/\\@?#"):
            raise ValueError("DOCUMENT_MALWARE_SCANNER_HOST must be a hostname or IP address")
        return host

    @field_validator("core_authorization_timeout_seconds")
    @classmethod
    def require_finite_core_timeout(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError("Core authorization timeout must be a finite positive number")
        return value

    @model_validator(mode="after")
    def validate_runtime_mode(self):
        if self.cloud_tasks_dispatch_enabled:
            from lumi_service_auth.cloud_tasks import JobTarget

            JobTarget(
                self.cloud_tasks_project,
                self.cloud_tasks_region,
                self.cloud_tasks_queue,
                self.cloud_tasks_worker_job,
                self.cloud_tasks_invoker_service_account,
            )
        if not math.isfinite(self.ai_timeout_seconds) or self.ai_timeout_seconds <= 0:
            raise ValueError("AI timeout must be a finite positive number")
        if not math.isfinite(self.malware_scanner_connect_timeout_seconds) or not math.isfinite(
            self.malware_scanner_read_timeout_seconds
        ):
            raise ValueError("Malware scanner timeouts must be finite")
        if self.ai_mode == "mock" and self.environment == "production":
            raise ValueError("Mock AI is not allowed in Production")
        if self.storage_backend == "gcs" and not self.gcs_bucket_name:
            raise ValueError("DOCUMENT_GCS_BUCKET_NAME is required for GCS storage")
        if self.storage_backend == "local" and self.cloud_run_iam_auth_enabled:
            raise ValueError("Cloud Run Document profile requires persistent GCS storage")
        if self.cloud_run_iam_auth_enabled and (
            self.malware_scanner_mode != "on_demand" or not self.malware_signatures_bucket
        ):
            raise ValueError("Cloud Run Document requires on-demand scanning and GCS signatures")
        if self.gcs_prefix:
            from document_service.storage.interface import validate_storage_key

            validate_storage_key(self.gcs_prefix.rstrip("/"))
        if self.ai_mode == "http" and (
            self.ai_api_url is None or self.document_internal_url is None
        ):
            raise ValueError("HTTP AI mode requires both AI and Document internal service URLs")
        if self.worker_poll_min_seconds > self.worker_poll_max_seconds:
            raise ValueError("Worker polling minimum must not exceed its maximum")
        if self.worker_backoff_min_seconds > self.worker_backoff_max_seconds:
            raise ValueError("Worker backoff minimum must not exceed its maximum")
        if self.worker_lease_seconds <= self.ai_timeout_seconds:
            raise ValueError("Worker lease must exceed the AI request timeout")
        return self


settings = Settings()
