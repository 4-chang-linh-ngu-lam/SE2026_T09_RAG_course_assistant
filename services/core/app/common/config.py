from typing import Literal
from urllib.parse import urlsplit

from pydantic import EmailStr, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = (
        "postgresql+psycopg://rag_course:change-me-local-only@localhost:5432/rag_course"
    )
    cors_origins: list[str] = ["http://localhost:3000"]
    database_connect_timeout_seconds: int = Field(default=3, gt=0)
    database_pool_timeout_seconds: int = Field(default=3, gt=0)
    database_pool_size: int = Field(default=5, gt=0)
    database_max_overflow: int = Field(default=10, ge=0)
    # Health/migrations can start without keys; authentication fails closed until configured.
    secret_key: SecretStr | None = Field(default=None, min_length=32)
    algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=15, gt=0)
    refresh_token_expire_days: int = Field(default=7, gt=0)
    email_verification_expire_hours: int = Field(default=24, gt=0)
    password_reset_expire_minutes: int = Field(default=60, gt=0)
    admin_invitation_expire_hours: int = Field(default=24, gt=0)
    student_activation_expire_hours: int = Field(default=24, gt=0)
    internal_service_secret: SecretStr | None = Field(default=None, min_length=32)
    cloud_run_iam_auth_enabled: bool = False
    core_cloud_tasks_dispatch_enabled: bool = False
    core_cloud_tasks_project: str = ""
    core_cloud_tasks_region: str = ""
    core_cloud_tasks_queue: str = ""
    core_cloud_tasks_worker_job: str = ""
    core_cloud_tasks_invoker_service_account: str = ""
    service_jwt_identity: str | None = None
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: str | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str | None = None
    service_jwt_issued_audiences: list[str] = Field(default_factory=list)
    service_jwt_issued_scopes: list[str] = Field(default_factory=list)
    service_jwt_ttl_seconds: int = Field(default=300, gt=0, le=300)
    service_jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=30)
    notification_api_url: str | None = None
    notification_timeout_seconds: float = Field(default=3, gt=0, le=30)
    notification_backoff_max_seconds: int = Field(default=300, gt=0, le=86400)
    cookie_secure: bool = True
    cookie_httponly: Literal[True] = True
    cookie_samesite: Literal["lax"] = "lax"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: EmailStr | None = None
    smtp_security: Literal["starttls", "tls"] = "starttls"
    smtp_timeout_seconds: float = Field(default=10, gt=0)
    public_web_url: str | None = None
    auth_login_max_failures: int = Field(default=5, gt=0)
    auth_login_window_seconds: int = Field(default=60, gt=0)
    auth_register_limit: int = Field(default=3, gt=0)
    auth_forgot_limit: int = Field(default=3, gt=0)
    auth_request_window_seconds: int = Field(default=3600, gt=0)
    auth_reset_limit: int = Field(default=5, gt=0)
    auth_rate_limit_max_keys: int = Field(default=10000, gt=0)
    auth_idempotency_max_keys: int = Field(default=1000, gt=0)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("smtp_from", mode="before")
    @classmethod
    def blank_smtp_from_is_unconfigured(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("public_web_url", mode="before")
    @classmethod
    def public_web_url_is_an_origin(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("PUBLIC_WEB_URL must be a web origin")  # noqa: TRY004 -- Pydantic validators must raise ValueError for ValidationError
        parsed = urlsplit(value.strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("PUBLIC_WEB_URL must be an origin without path, query, or fragment")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("PUBLIC_WEB_URL must use HTTPS outside local development")
        return f"{parsed.scheme}://{parsed.netloc}"

    @field_validator("notification_api_url", mode="before")
    @classmethod
    def notification_api_url_is_an_origin(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("NOTIFICATION_API_URL must be an HTTP origin")  # noqa: TRY004 -- Pydantic validators use ValueError
        parsed = urlsplit(value.strip())
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("NOTIFICATION_API_URL must be an HTTP origin") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or (port is not None and not 1 <= port <= 65535)
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("NOTIFICATION_API_URL must be an HTTP origin")
        return f"{parsed.scheme}://{parsed.netloc}"


settings = Settings()
