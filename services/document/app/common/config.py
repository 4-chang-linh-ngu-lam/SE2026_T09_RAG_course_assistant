from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    database_url: str = Field(
        default="postgresql+psycopg://document@localhost:5432/document",
        validation_alias=AliasChoices("DATABASE_URL", "DOCUMENT_DATABASE_URL"),
    )
    core_api_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DOCUMENT_CORE_API_URL", "CORE_API_URL"),
    )
    internal_service_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("DOCUMENT_INTERNAL_SERVICE_SECRET", "INTERNAL_SERVICE_SECRET"),
    )
    document_storage_path: Path = Path("./storage")
    document_storage_backend: Literal["local", "gcs"] = "local"
    document_gcs_bucket_name: str | None = None
    document_gcs_prefix: str = "documents"
    document_storage_mode: Literal["local", "s3"] = "local"
    document_s3_endpoint_url: str | None = None
    document_s3_bucket: str | None = None
    document_s3_access_key: SecretStr | None = None
    document_s3_secret_key: SecretStr | None = None
    document_s3_region: str = "us-east-1"
    document_s3_sse: Literal["AES256", "aws:kms"] | None = None
    document_s3_sse_kms_key_id: str | None = None
    document_max_size_bytes: int = Field(default=104_857_600, gt=0)
    document_max_pages: int = Field(default=300, gt=0)
    idp_package_path: Path | None = None
    # Optional PaddleOCR-VL llama-server (loopback origin, e.g. a sidecar
    # sharing this container's network) used as the primary reader of OCR
    # pages. Unset: Tesseract only. The revision names the served weights.
    idp_vl_ocr_url: str | None = None
    idp_vl_ocr_revision: str | None = None
    idp_vl_ocr_parallel: int = Field(default=1, ge=1, le=16)
    # Optional PP-DocLayoutV3 HTTP server (loopback origin over sidecar/tunnel).
    idp_layout_url: str | None = None
    idp_layout_revision: str | None = None
    idp_layout_policy: Literal["default", "v3_vl16"] = "v3_vl16"
    idp_profile: Literal["auto", "general", "math_vi"] = "auto"
    idp_ocr_language: str = "vie"
    idp_vlm_mode: Literal["selective", "full", "off"] = "selective"
    idp_tables: Literal["auto", "on", "off"] = "auto"
    idp_table_engine: Literal["auto", "pymupdf", "pdfplumber"] = "auto"
    idp_region_recovery: bool = True
    idp_dual_read_enabled: bool = False
    idp_layout_model_dir: Path | None = None
    idp_layout_device: Literal["cpu", "gpu"] = "cpu"
    idp_model_serving_mode: Literal["remote", "auto", "in_process"] = "remote"
    idp_allowed_model_hosts: list[str] = Field(default_factory=list)
    idp_model_service_key: SecretStr | None = None
    idp_cpu_workers: int = Field(default=4, ge=1, le=32)
    idp_page_batch_size: int = Field(default=8, ge=1, le=64)
    document_worker_concurrency: int = Field(default=1, ge=1, le=8)
    document_worker_lease_seconds: int = Field(default=300, gt=0)
    document_worker_poll_seconds: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    document_worker_max_attempts: int = Field(default=3, ge=1)
    core_client_timeout_seconds: float = Field(default=3.0, gt=0)
    ai_api_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DOCUMENT_AI_API_URL", "AI_API_URL"),
    )
    ai_internal_service_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("DOCUMENT_AI_INTERNAL_SERVICE_SECRET", "AI_INTERNAL_SERVICE_SECRET"),
    )
    # The relay holds the outbox row lock during these short index/revocation calls.
    ai_client_timeout_seconds: float = Field(default=15.0, gt=0)
    idp_external_ocr_enabled: bool = False
    document_malware_scanner_mode: Literal["clamd", "on_demand"] = "clamd"
    document_malware_scanner_host: str | None = None
    document_malware_scanner_port: int = Field(default=3310, ge=1, le=65535)
    document_malware_scanner_executable: str = "clamscan"
    document_malware_scanner_signatures: Path = Path("/var/lib/clamav")
    document_malware_signatures_bucket: str | None = None
    document_malware_signatures_prefix: str = "clamav/signatures"
    document_malware_signatures_max_age_seconds: int = Field(default=259200, gt=0, le=604800)
    document_malware_scanner_connect_timeout_seconds: float = Field(default=3, gt=0, le=30)
    document_malware_scanner_read_timeout_seconds: float = Field(default=180, gt=0, le=600)
    cors_origins: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_storage_configuration(self) -> "Settings":
        if self.document_storage_backend == "gcs":
            bucket_name = self.document_gcs_bucket_name
            if not bucket_name or not bucket_name.strip():
                raise ValueError("DOCUMENT_GCS_BUCKET_NAME is required for GCS storage")
            if any(char in bucket_name for char in "/\\?#@"):
                raise ValueError("DOCUMENT_GCS_BUCKET_NAME must be a bucket name")
        return self

    @field_validator(
        "idp_package_path",
        "idp_vl_ocr_url",
        "idp_vl_ocr_revision",
        "idp_layout_url",
        "idp_layout_revision",
        "idp_layout_model_dir",
        "idp_model_service_key",
        "document_s3_endpoint_url",
        "document_s3_bucket",
        "document_s3_access_key",
        "document_s3_secret_key",
        "document_s3_sse",
        "document_s3_sse_kms_key_id",
        "ai_api_url",
        "ai_internal_service_secret",
        "document_malware_scanner_host",
        "document_malware_signatures_bucket",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def use_psycopg(cls, value: str) -> str:
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+psycopg://", 1)
        return value

    @field_validator("document_malware_scanner_host")
    @classmethod
    def validate_malware_scanner_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        host = value.strip()
        if not host or any(character in host for character in "/\\@?#"):
            raise ValueError("DOCUMENT_MALWARE_SCANNER_HOST must be a hostname or IP address")
        return host


@lru_cache
def get_settings() -> Settings:
    return Settings()


Config = Annotated[Settings, Depends(get_settings)]
