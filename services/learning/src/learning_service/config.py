from math import isfinite
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    database_url: SecretStr | None = None
    database_admin_url: SecretStr | None = None
    database_name: str = "lumi_learning"
    database_user: str = "lumi_learning"
    database_password: SecretStr | None = None
    allow_local_database_provisioning: bool = False
    core_api_url: str = "http://core:8000"
    core_timeout_seconds: float = Field(default=2.0, gt=0)
    service_jwt_identity: str = "learning"
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: str | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str = "learning"
    service_jwt_issued_audiences: list[str] = Field(
        default_factory=lambda: ["core", "notification", "document", "ai"]
    )
    service_jwt_issued_scopes: list[str] = Field(
        default_factory=lambda: [
            "core:auth:introspect",
            "core:check_access",
            "core:analytics:school-class-ids:read",
            "notification:events:write",
            "document:rag_scope:read",
            "document:rag_scope:validate",
            "ai:question-generation:submit",
            "ai:question-generation:status",
            "ai:grading:submit",
            "ai:grading:status",
        ]
    )
    notification_api_url: str = "http://notification:8300"
    notification_timeout_seconds: float = Field(default=3, gt=0, le=30)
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
    ai_mode: Literal["disabled", "http", "mock"] = "disabled"
    ai_short_essay_generation_enabled: bool = False
    ai_api_url: str | None = None
    ai_timeout_seconds: float = Field(default=10, gt=0)
    worker_lease_seconds: int = Field(default=30, gt=0)
    worker_poll_seconds: float = Field(default=2, gt=0)
    document_api_url: str | None = None
    document_timeout_seconds: float = Field(default=3, gt=0, le=30)
    model_config = SettingsConfigDict(env_prefix="LEARNING_", env_file=".env", extra="ignore")

    @field_validator("database_url", "database_admin_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if (
            value is not None
            and make_url(value.get_secret_value()).drivername != "postgresql+psycopg"
        ):
            raise ValueError("Learning database URLs must use postgresql+psycopg")
        return value

    @field_validator("core_api_url", "notification_api_url")
    @classmethod
    def validate_core_origin(cls, value: str) -> str:
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("Learning dependency URLs must be HTTP origins") from None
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
            raise ValueError("Learning dependency URLs must be HTTP origins")
        return f"{parsed.scheme}://{parsed.netloc}"

    @field_validator("ai_api_url", "document_api_url")
    @classmethod
    def validate_optional_dependency_origin(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            parsed = urlsplit(value.strip())
            port = parsed.port
        except ValueError:
            raise ValueError("AI and Document dependency URLs must be HTTP origins") from None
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
            raise ValueError("AI and Document dependency URLs must be HTTP origins")
        return f"{parsed.scheme}://{parsed.netloc}"

    @model_validator(mode="after")
    def validate_ai_mode(self):
        if self.cloud_tasks_dispatch_enabled:
            from lumi_service_auth.cloud_tasks import JobTarget

            JobTarget(
                self.cloud_tasks_project,
                self.cloud_tasks_region,
                self.cloud_tasks_queue,
                self.cloud_tasks_worker_job,
                self.cloud_tasks_invoker_service_account,
            )
        if self.ai_mode == "mock" and self.environment != "testing":
            raise ValueError("Mock AI is only allowed in Testing")
        if self.ai_mode == "http" and not self.ai_api_url:
            raise ValueError("HTTP AI mode requires LEARNING_AI_API_URL")
        if (
            not isfinite(self.core_timeout_seconds)
            or not isfinite(self.ai_timeout_seconds)
            or not isfinite(self.document_timeout_seconds)
        ):
            raise ValueError("Service timeouts must be finite")
        if self.worker_lease_seconds <= max(
            self.ai_timeout_seconds, self.notification_timeout_seconds
        ):
            raise ValueError("Learning worker lease must exceed dependency request timeouts")
        return self


settings = Settings()
