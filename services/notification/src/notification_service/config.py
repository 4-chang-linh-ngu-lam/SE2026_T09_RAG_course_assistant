from math import isfinite
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    database_url: SecretStr | None = None
    database_admin_url: SecretStr | None = None
    database_name: str = "lumi_notification"
    database_user: str = "lumi_notification"
    database_password: SecretStr | None = None
    allow_local_database_provisioning: bool = False
    core_api_url: str = "http://core:8000"
    learning_api_url: str = "http://learning:8200"
    dependency_timeout_seconds: float = Field(default=3, gt=0, le=30)
    service_jwt_identity: str = "notification"
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: str | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str = "notification"
    service_jwt_issued_audiences: list[str] = Field(default_factory=lambda: ["core", "learning"])
    service_jwt_issued_scopes: list[str] = Field(
        default_factory=lambda: [
            "core:auth:introspect",
            "core:notifications:resolve",
            "learning:notifications:resolve",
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
    environment: Literal["development", "testing", "production"] = "production"
    worker_lease_seconds: int = Field(default=60, gt=0)
    worker_poll_seconds: float = Field(default=2, gt=0, le=60)
    worker_backoff_min_seconds: int = Field(default=5, gt=0)
    worker_backoff_max_seconds: int = Field(default=300, gt=0, le=86400)
    worker_circuit_failure_threshold: int = Field(default=5, gt=0)
    worker_circuit_window_seconds: int = Field(default=30, gt=0)
    worker_circuit_cooldown_seconds: int = Field(default=30, gt=0)

    model_config = SettingsConfigDict(env_prefix="NOTIFICATION_", env_file=".env", extra="ignore")

    @field_validator("database_url", "database_admin_url")
    @classmethod
    def postgres_only(cls, value: SecretStr | None) -> SecretStr | None:
        if (
            value is not None
            and make_url(value.get_secret_value()).drivername != "postgresql+psycopg"
        ):
            raise ValueError("Notification database URLs must use postgresql+psycopg")
        return value

    @field_validator("core_api_url", "learning_api_url")
    @classmethod
    def validate_http_origin(cls, value: str) -> str:
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("Service URLs must be HTTP origins") from None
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
            raise ValueError("Service URLs must be HTTP origins")
        return f"{parsed.scheme}://{parsed.netloc}"

    @model_validator(mode="after")
    def validate_runtime(self):
        if self.cloud_tasks_dispatch_enabled:
            from lumi_service_auth.cloud_tasks import JobTarget

            JobTarget(
                self.cloud_tasks_project,
                self.cloud_tasks_region,
                self.cloud_tasks_queue,
                self.cloud_tasks_worker_job,
                self.cloud_tasks_invoker_service_account,
            )
        if self.service_jwt_identity != "notification":
            raise ValueError("Notification Service JWT identity must be notification")
        if self.service_jwt_expected_audience != "notification":
            raise ValueError("Notification Service JWT audience must be notification")
        if not isfinite(self.dependency_timeout_seconds) or self.dependency_timeout_seconds <= 0:
            raise ValueError("Dependency timeout must be finite and positive")
        if self.worker_lease_seconds <= self.dependency_timeout_seconds:
            raise ValueError("Worker lease must exceed dependency timeout")
        if self.worker_backoff_min_seconds > self.worker_backoff_max_seconds:
            raise ValueError("Worker backoff minimum must not exceed its maximum")
        return self


settings = Settings()
