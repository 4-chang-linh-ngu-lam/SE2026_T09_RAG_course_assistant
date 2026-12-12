from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True, env_ignore_empty=True)

    ai_database_url: SecretStr | None = None
    ai_database_pool_size: int = Field(default=5, ge=1, le=50)
    ai_database_max_overflow: int = Field(default=5, ge=0, le=50)
    ai_database_pool_timeout_seconds: float = Field(default=3, gt=0, le=30)
    ai_database_connect_timeout_seconds: int = Field(default=3, ge=1, le=15)
    ai_budget_ledger_backend: Literal["sqlite", "postgres"] = "sqlite"
    ai_cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    ai_environment: Literal["service", "testing", "local_dev"] = "service"
    lumi_environment: Literal["development", "testing", "production"] = "development"
    ai_testing_controlled_generator_enabled: bool = False
    ai_testing_generator_latency_ms: int = Field(default=0, ge=0, le=2000)
    ai_testing_generator_fault_mode: Literal["none", "error", "timeout"] = "none"
    ai_testing_recovery_delay_seconds: float = Field(default=0, ge=0, le=120)

    core_api_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8000")
    service_jwt_identity: str = "ai"
    service_jwt_issuer: str | None = None
    service_jwt_key_id: str | None = None
    service_jwt_private_key_file: Path | None = None
    service_jwt_trusted_keys_json: str | None = None
    service_jwt_expected_audience: str = "ai"
    service_jwt_issued_audiences: list[str] = Field(
        default_factory=lambda: ["core", "document", "learning"]
    )
    service_jwt_issued_scopes: list[str] = Field(
        default_factory=lambda: [
            "core:auth:introspect",
            "core:check_access",
            "document:rag_scope:read",
            "document:rag_scope:validate",
            "document:file:read",
            "document:index:rebuild",
            "document:index:rebuild:status",
            "learning:assessment-policy:check",
            "ai:ingestion:submit",
            "ai:ingestion:status",
            "ai:question-generation:submit",
            "ai:question-generation:status",
            "ai:grading:submit",
            "ai:grading:status",
        ]
    )
    service_jwt_ttl_seconds: int = Field(default=300, gt=0, le=300)
    service_jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=30)
    cloud_run_iam_auth_enabled: bool = False
    ai_index_root: Path | None = None
    ai_index_storage_backend: Literal["local", "gcs"] = "local"
    ai_index_gcs_bucket_name: str | None = None
    ai_index_gcs_prefix: str = "rag/indexes"
    ai_embedding_model_path: Path | None = None
    ai_embedding_tokenizer_path: Path | None = None
    ai_embedding_tokenizer_encoding: Literal["cl100k_base"] | None = None
    ai_embedding_repo: str | None = None
    ai_embedding_revision: str | None = None
    ai_embedding_variant: str | None = None
    ai_embedding_threads: int = Field(default=2, ge=1, le=16)
    ai_embedding_max_tokens: int = Field(default=512, ge=8, le=8192)
    ai_embedding_backend: Literal["local", "external"] = "local"
    ai_embedding_external_endpoint: AnyHttpUrl | None = None
    ai_embedding_external_api_key: SecretStr | None = None
    ai_embedding_external_api_key_file: Path | None = None
    ai_embedding_external_model: str | None = None
    ai_embedding_external_provider: str | None = None
    ai_embedding_external_openrouter_provider: Literal["openai"] | None = None
    ai_embedding_external_dimensions: int | None = Field(default=None, ge=1, le=65536)
    ai_embedding_external_max_request_tokens: int | None = Field(default=None, ge=1)
    ai_embedding_external_price_per_million: Decimal | None = Field(default=None, gt=0)
    ai_embedding_external_quota_verified: bool = False
    ai_embedding_external_rpm_limit: int | None = Field(default=None, ge=1)
    ai_embedding_external_tpm_limit: int | None = Field(default=None, ge=1)
    ai_reranker_model_path: Path | None = None
    ai_reranker_tokenizer_path: Path | None = None
    ai_reranker_repo: str | None = None
    ai_reranker_revision: str | None = None
    ai_reranker_variant: str | None = None
    ai_reranker_threads: int = Field(default=2, ge=1, le=16)
    ai_reranker_max_tokens: int = Field(default=512, ge=8, le=8192)
    ai_reranker_backend: Literal["local", "external"] = "local"
    ai_reranker_external_endpoint: AnyHttpUrl | None = None
    ai_reranker_external_api_key: SecretStr | None = None
    ai_reranker_external_api_key_file: Path | None = None
    ai_reranker_external_model: str | None = None
    ai_reranker_external_provider: str | None = None
    ai_reranker_external_openrouter_provider: Literal["cohere"] | None = None
    ai_reranker_external_max_request_tokens: int | None = Field(default=None, ge=1)
    ai_reranker_external_max_documents: int = Field(default=32, ge=1, le=1000)
    ai_reranker_external_price_per_million: Decimal | None = Field(default=None, gt=0)
    ai_reranker_external_quota_verified: bool = False
    ai_reranker_external_maximum_guaranteed: bool = False
    ai_reranker_external_rpm_limit: int | None = Field(default=None, ge=1)
    ai_reranker_external_tpm_limit: int | None = Field(default=None, ge=1)
    ai_ocr_backend: Literal["local", "external", "disabled"] = "local"
    ai_ocr_external_auth_mode: Literal["api_key"] = "api_key"
    ai_ocr_external_endpoint: AnyHttpUrl | None = None
    ai_ocr_external_api_key: SecretStr | None = None
    ai_ocr_external_api_key_file: Path | None = None
    ai_ocr_external_model: str | None = None
    ai_ocr_external_provider: str | None = None
    ai_ocr_external_openrouter_provider: str = "DeepInfra"
    ai_ocr_external_languages: list[str] = Field(default_factory=lambda: ["vie", "eng"])
    ai_ocr_external_price_per_page_usd: Decimal | None = Field(default=None, gt=0)
    ai_ocr_external_max_image_bytes: int = Field(default=20_000_000, ge=1, le=50_000_000)
    ai_ocr_external_quota_verified: bool = False
    ai_ocr_external_billing_safety_confirmed: bool = False
    ai_ocr_external_maximum_price_guaranteed: bool = False
    ai_ocr_external_max_pages_per_request: int = Field(default=1, ge=1, le=1)
    ai_ocr_external_rpm_limit: int | None = Field(default=None, ge=1)
    ai_quiz_external_verify: Literal["basic", "solver", "full"] = "solver"
    ai_learning_short_essay_enabled: bool = False

    document_mode: Literal["disabled", "http", "local_dev"] = "disabled"
    document_api_url: AnyHttpUrl | None = None
    learning_mode: Literal["disabled", "http"] = "disabled"
    learning_api_url: AnyHttpUrl | None = None
    ai_dependency_timeout_seconds: float = Field(default=3, gt=0, le=30)

    llama_mode: Literal["disabled", "local", "openai_compatible"] = "disabled"
    llama_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8080")
    llm_api_base: AnyHttpUrl | None = None
    llm_api_key: SecretStr | None = None
    llm_api_key_file: Path | None = None
    llm_model: str = Field(default="deepseek-chat", min_length=1, max_length=128)
    llm_openrouter_provider: str | None = Field(
        default=None, max_length=128, pattern=r"^[a-z0-9-]+(?:/[a-z0-9-]+)*$"
    )
    llm_openrouter_max_prompt_price: Decimal | None = Field(
        default=None, gt=0, le=Decimal("2.50")
    )
    llm_openrouter_max_completion_price: Decimal | None = Field(
        default=None, gt=0, le=Decimal("15.00")
    )
    llm_context_tokens: int | None = Field(default=None, ge=833, le=131072)
    ai_openrouter_budget_usd: Decimal = Field(
        default=Decimal("2.50"), gt=0, le=Decimal("2.50")
    )
    ai_openrouter_budget_path: Path | None = None
    ai_openrouter_max_concurrent_requests: int = Field(default=1, ge=1, le=8)
    ai_openrouter_max_requests_per_minute: int = Field(default=1, ge=1, le=60)
    ai_openrouter_provider_quota_verified: bool = False
    ai_openrouter_local_rate_limits_enforced: bool = False
    ai_openrouter_provider_rpm_limit: int | None = Field(default=None, ge=1, le=10_000)
    ai_openrouter_provider_tpm_limit: int | None = Field(default=None, ge=1, le=10_000_000)
    ai_openrouter_billing_safety_confirmed: bool = False
    ai_external_provider_approved: bool = False
    ai_external_provider_name: str | None = None
    ai_external_max_prompt_price_per_million: Decimal | None = Field(default=None, gt=0, le=Decimal("2.50"))
    ai_external_max_completion_price_per_million: Decimal | None = Field(default=None, gt=0, le=Decimal("15.00"))
    ai_external_budget_usd: Decimal = Field(default=Decimal("2.50"), gt=0, le=Decimal("2.50"))
    ai_external_max_concurrent_requests: int = Field(default=1, ge=1, le=8)
    ai_external_max_requests_per_minute: int = Field(default=1, ge=1, le=60)
    ai_external_provider_quota_verified: bool = False
    ai_external_provider_rpm_limit: int | None = Field(default=None, ge=1, le=10_000)
    ai_external_provider_tpm_limit: int | None = Field(default=None, ge=1, le=10_000_000)
    ai_external_billing_safety_confirmed: bool = False
    llama_model_path: Path | None = None
    llama_server_path: Path | None = None
    llama_model_repo: str | None = Field(default=None, min_length=1)
    llama_model_revision: str | None = Field(default=None, min_length=1)
    llama_model_variant: str | None = Field(default=None, min_length=1)
    llama_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    llama_context_tokens: int = Field(default=4096, ge=833, le=32768)
    llama_output_ceiling: int = Field(default=768, ge=768, le=2048)
    llama_timeout_seconds: float = Field(default=180, gt=0, le=600)

    ai_rag_workers: int = Field(default=4, ge=2, le=32)
    ai_background_workers: int = Field(default=2, ge=1, le=16)
    ai_inline_quiz_execution: bool = True
    ai_rag_admission_seconds: float = Field(default=3, gt=0, le=30)
    ai_llm_slots: int | None = Field(default=None, ge=1, le=32)
    ai_qa_judge_enabled: bool = True
    ai_sentence_id_citations: bool = True
    ai_step_v2_enabled: bool = True
    ai_soft_landing_enabled: bool = True
    ai_turn_deadline_seconds: float = Field(default=25.0, gt=3, le=120)
    ai_worker_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    ai_stale_operation_seconds: int = Field(default=300, ge=30, le=3600)
    ai_ingestion_max_file_bytes: int = Field(default=52_428_800, ge=1, le=104_857_600)
    ai_ingestion_timeout_seconds: float = Field(default=120, gt=0, le=300)
    ai_ingestion_backoff_min_seconds: int = Field(default=5, gt=0, le=300)
    ai_ingestion_backoff_max_seconds: int = Field(default=300, gt=0, le=3600)

    @field_validator("ai_database_url")
    @classmethod
    def postgres_url(cls, secret: SecretStr | None) -> SecretStr | None:
        if secret is not None:
            try:
                url = make_url(secret.get_secret_value())
            except (ArgumentError, ValueError):
                raise ValueError("AI_DATABASE_URL must be a psycopg PostgreSQL URL") from None
            if url.drivername != "postgresql+psycopg" or not url.database:
                raise ValueError("AI_DATABASE_URL must be a psycopg PostgreSQL URL")
        return secret

    @field_validator("core_api_url", "document_api_url", "learning_api_url", "llama_url")
    @classmethod
    def origin_only(cls, url: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if url and (url.username or url.password or url.path != "/" or url.query or url.fragment):
            raise ValueError("Expected an HTTP origin without credentials")
        return url

    @field_validator("ai_cors_origins")
    @classmethod
    def explicit_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            normalized = str(cls.origin_only(AnyHttpUrl(origin))).rstrip("/")
            if origin != normalized:
                raise ValueError("Expected exact CORS origins without trailing slash")
        return origins

    @model_validator(mode="after")
    def check_modes(self) -> "Settings":
        if self.ai_index_storage_backend == "gcs" and not self.ai_index_gcs_bucket_name:
            raise ValueError("AI_INDEX_GCS_BUCKET_NAME is required for GCS index storage")
        if self.cloud_run_iam_auth_enabled and (
            self.ai_index_storage_backend != "gcs" or self.ai_budget_ledger_backend != "postgres"
        ):
            raise ValueError("Cloud Run AI profile requires GCS index storage and PostgreSQL budget ledger")
        if self.cloud_run_iam_auth_enabled and self.llama_mode == "local":
            raise ValueError("Cloud Run AI profile cannot run local neural inference")
        if self.cloud_run_iam_auth_enabled and any(
            (
                self.ai_embedding_model_path,
                self.ai_embedding_tokenizer_path if self.ai_embedding_backend == "local" else None,
                self.ai_reranker_model_path,
                self.ai_reranker_tokenizer_path,
            )
        ):
            raise ValueError("Cloud Run AI profile cannot load local neural model artifacts")
        if self.ai_embedding_backend == "external":
            if self.ai_embedding_external_api_key_file is not None:
                try:
                    api_key = self.ai_embedding_external_api_key_file.read_text(encoding="ascii").strip()
                except (OSError, UnicodeError):
                    raise ValueError("External embedding key file is unreadable") from None
                if not api_key or self.ai_embedding_external_api_key is not None:
                    raise ValueError("Configure exactly one external embedding key source")
                self.ai_embedding_external_api_key = SecretStr(api_key)
            endpoint = self.ai_embedding_external_endpoint
            openrouter_embedding = endpoint is not None and endpoint.host == "openrouter.ai"
            tokenizer_configured = bool(
                self.ai_embedding_tokenizer_path or self.ai_embedding_tokenizer_encoding
            )
            if not all((endpoint, self.ai_embedding_external_api_key, self.ai_embedding_external_model,
                        self.ai_embedding_external_provider, self.ai_embedding_external_dimensions,
                        self.ai_embedding_external_max_request_tokens,
                        self.ai_embedding_external_price_per_million, tokenizer_configured,
                        self.ai_embedding_external_rpm_limit, self.ai_embedding_external_tpm_limit)):
                raise ValueError("External embedding requires explicit endpoint, model, tokenizer and budget limits")
            if endpoint.scheme != "https" or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ValueError("External embedding endpoint must be credential-free HTTPS")
            if self.ai_embedding_tokenizer_path and self.ai_embedding_tokenizer_encoding:
                raise ValueError("Configure only one external embedding tokenizer source")
            if openrouter_embedding:
                if (
                    self.ai_embedding_external_model != "openai/text-embedding-3-small"
                    or self.ai_embedding_external_openrouter_provider != "openai"
                    or self.ai_embedding_tokenizer_encoding != "cl100k_base"
                    or self.ai_embedding_tokenizer_path is not None
                    or self.ai_embedding_external_dimensions != 1024
                ):
                    raise ValueError("OpenRouter embeddings must pin the approved model, dimension and tokenizer")
                if not (
                    self.ai_embedding_external_quota_verified
                    or self.ai_openrouter_local_rate_limits_enforced
                ):
                    raise ValueError("OpenRouter embeddings require verified or explicitly enforced rate limits")
            elif self.ai_embedding_external_openrouter_provider is not None:
                raise ValueError("OpenRouter embedding routing requires an OpenRouter endpoint")
            if not self.ai_external_provider_approved or self.llama_mode != "openai_compatible":
                raise ValueError("External embedding requires the approved shared budget ledger")
            if not self.ai_embedding_external_quota_verified and not (
                openrouter_embedding and self.ai_openrouter_local_rate_limits_enforced
            ):
                raise ValueError("Embedding provider quota must be verified or bounded by OpenRouter local limits")
            max_rpm = (self.ai_openrouter_max_requests_per_minute
                       if self.llm_api_base and self.llm_api_base.host == "openrouter.ai"
                       else self.ai_external_max_requests_per_minute)
            if (max_rpm > self.ai_embedding_external_rpm_limit
                    or max_rpm * self.ai_embedding_external_max_request_tokens > self.ai_embedding_external_tpm_limit):
                raise ValueError("Shared budget rate exceeds external embedding provider quota")
            if self.cloud_run_iam_auth_enabled and self.ai_budget_ledger_backend != "postgres":
                raise ValueError("Cloud Run embeddings require the PostgreSQL budget ledger")
        if self.ai_reranker_backend == "external":
            if self.ai_reranker_external_api_key_file is not None:
                try:
                    api_key = self.ai_reranker_external_api_key_file.read_text(encoding="ascii").strip()
                except (OSError, UnicodeError):
                    raise ValueError("External reranker key file is unreadable") from None
                if not api_key or self.ai_reranker_external_api_key is not None:
                    raise ValueError("Configure exactly one external reranker key source")
                self.ai_reranker_external_api_key = SecretStr(api_key)
            endpoint = self.ai_reranker_external_endpoint
            openrouter_reranker = endpoint is not None and endpoint.host == "openrouter.ai"
            if not all((endpoint, self.ai_reranker_external_api_key, self.ai_reranker_external_model,
                        self.ai_reranker_external_provider, self.ai_reranker_external_max_request_tokens,
                        self.ai_reranker_external_price_per_million, self.ai_reranker_external_rpm_limit,
                        self.ai_reranker_external_tpm_limit)):
                raise ValueError("External reranker requires explicit endpoint, model and budget limits")
            if endpoint.scheme != "https" or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ValueError("External reranker endpoint must be credential-free HTTPS")
            if openrouter_reranker:
                if (
                    self.ai_reranker_external_model != "cohere/rerank-5-fast"
                    or self.ai_reranker_external_openrouter_provider != "cohere"
                ):
                    raise ValueError("OpenRouter reranking must pin the accepted Cohere model/provider")
                if not (
                    self.ai_reranker_external_quota_verified
                    or self.ai_openrouter_local_rate_limits_enforced
                ):
                    raise ValueError("OpenRouter reranking requires verified or enforced rate limits")
            elif self.ai_reranker_external_openrouter_provider is not None:
                raise ValueError("OpenRouter reranking requires an OpenRouter endpoint")
            if not self.ai_external_provider_approved or self.llama_mode != "openai_compatible":
                raise ValueError("External reranker requires the approved shared budget ledger")
            if (not self.ai_reranker_external_quota_verified
                and not (openrouter_reranker and self.ai_openrouter_local_rate_limits_enforced)):
                raise ValueError("Reranker quota must be verified or bounded by OpenRouter local limits")
            if not self.ai_reranker_external_maximum_guaranteed:
                raise ValueError("External reranker quota and billable token maximum must be verified")
            max_rpm = (self.ai_openrouter_max_requests_per_minute
                       if self.llm_api_base and self.llm_api_base.host == "openrouter.ai"
                       else self.ai_external_max_requests_per_minute)
            if (max_rpm > self.ai_reranker_external_rpm_limit
                    or max_rpm * self.ai_reranker_external_max_request_tokens > self.ai_reranker_external_tpm_limit):
                raise ValueError("Shared budget rate exceeds external reranker provider quota")
        if self.ai_ocr_backend == "external":
            if self.ai_ocr_external_auth_mode == "api_key" and self.ai_ocr_external_api_key_file is not None:
                try:
                    api_key = self.ai_ocr_external_api_key_file.read_text(encoding="ascii").strip()
                except (OSError, UnicodeError):
                    raise ValueError("External OCR key file is unreadable") from None
                if not api_key or self.ai_ocr_external_api_key is not None:
                    raise ValueError("Configure exactly one external OCR key source")
                self.ai_ocr_external_api_key = SecretStr(api_key)
            endpoint = self.ai_ocr_external_endpoint
            common_ocr_fields = (
                endpoint,
                self.ai_ocr_external_model,
                self.ai_ocr_external_provider,
                self.ai_ocr_external_price_per_page_usd,
                self.ai_ocr_external_rpm_limit,
            )
            if not all(common_ocr_fields) or (
                self.ai_ocr_external_auth_mode == "api_key"
                and self.ai_ocr_external_api_key is None
            ):
                raise ValueError("External OCR requires endpoint, model, price and quota")
            if self.ai_ocr_external_api_key is None:
                raise ValueError("External OCR API-key authentication requires a credential")
            if (
                endpoint is None
                or str(endpoint) != "https://openrouter.ai/api/v1/chat/completions"
                or self.ai_ocr_external_provider != "openrouter"
                or self.ai_ocr_external_model != "mistralai/mistral-small-3.2-24b-instruct"
                or self.ai_ocr_external_openrouter_provider != "DeepInfra"
            ):
                raise ValueError("OCR must use the pinned Mistral model and DeepInfra route through OpenRouter")
            if self.ai_ocr_external_price_per_page_usd < Decimal("0.0023192"):
                raise ValueError("OCR per-page ceiling must cover the maximum token reservation")
            if not self.ai_ocr_external_languages or any(
                not isinstance(language, str) or not language.strip()
                for language in self.ai_ocr_external_languages
            ) or len(set(self.ai_ocr_external_languages)) != len(self.ai_ocr_external_languages):
                raise ValueError("External OCR requires a verified unique language allowlist")
            if endpoint.scheme != "https" or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ValueError("External OCR endpoint must be credential-free HTTPS")
            ocr_rate_limit_safe = self.ai_ocr_external_quota_verified or (
                endpoint is not None
                and endpoint.host == "openrouter.ai"
                and self.ai_openrouter_local_rate_limits_enforced
            )
            if not all((self.ai_external_provider_approved, ocr_rate_limit_safe,
                        self.ai_ocr_external_billing_safety_confirmed,
                        self.ai_ocr_external_maximum_price_guaranteed)):
                raise ValueError("External OCR requires provider approval, verified quota or OpenRouter local limits, billing safety and bounded request cost")
            if self.ai_budget_ledger_backend != "postgres" and self.cloud_run_iam_auth_enabled:
                raise ValueError("Cloud Run OCR requires the shared PostgreSQL budget ledger")
            if self.ai_budget_ledger_backend == "postgres" and self.ai_database_url is None:
                raise ValueError("PostgreSQL AI budget database is required for external OCR")
            max_rpm = (self.ai_openrouter_max_requests_per_minute
                       if self.llm_api_base and self.llm_api_base.host == "openrouter.ai"
                       else self.ai_external_max_requests_per_minute)
            if max_rpm > self.ai_ocr_external_rpm_limit:
                raise ValueError("Shared AI request rate exceeds external OCR provider quota")
        if self.cloud_run_iam_auth_enabled and self.ai_ocr_backend == "local":
            raise ValueError("Cloud Run cannot run local OCR/VLM")
        if self.document_mode == "local_dev" and self.ai_environment != "local_dev":
            raise ValueError("Local Document fixtures require AI_ENVIRONMENT=local_dev")
        testing_options_used = (
            self.ai_testing_controlled_generator_enabled
            or self.ai_testing_generator_latency_ms > 0
            or self.ai_testing_generator_fault_mode != "none"
            or self.ai_testing_recovery_delay_seconds > 0
        )
        if testing_options_used and (
            self.lumi_environment != "testing" or self.ai_environment != "testing"
        ):
            raise ValueError("AI Testing controls are available only in the isolated Testing environment")
        if not self.ai_testing_controlled_generator_enabled and (
            self.ai_testing_generator_latency_ms > 0
            or self.ai_testing_generator_fault_mode != "none"
        ):
            raise ValueError("Testing generator controls require the explicit controlled-provider gate")
        if self.ai_testing_controlled_generator_enabled and (
            self.lumi_environment != "testing"
            or self.ai_environment != "testing"
            or self.llama_mode != "disabled"
            or self.llm_api_base is not None
            or self.llm_api_key is not None
        ):
            raise ValueError(
                "The controlled generator requires isolated Testing mode and forbids external LLM configuration"
            )
        if self.ai_testing_recovery_delay_seconds and (
            self.lumi_environment != "testing" or self.ai_environment != "testing"
        ):
            raise ValueError("Recovery fault delay is Testing-only")
        if self.llm_api_key_file is not None:
            try:
                api_key = self.llm_api_key_file.read_text(encoding="ascii").strip()
            except (OSError, UnicodeError):
                raise ValueError("LLM_API_KEY_FILE is unavailable or unreadable") from None
            if not api_key or self.llm_api_key is not None:
                raise ValueError("Configure exactly one OpenRouter API key source")
            self.llm_api_key = SecretStr(api_key)
        if self.llm_api_base is not None and (
            self.llm_api_base.username
            or self.llm_api_base.password
            or self.llm_api_base.query
            or self.llm_api_base.fragment
        ):
            raise ValueError("LLM_API_BASE must not contain credentials or URL parameters")
        if self.llama_mode == "openai_compatible" and (
            self.llm_api_base is None
            or self.llm_api_key is None
            or not self.llm_api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "LLM_API_BASE and LLM_API_KEY are required when LLAMA_MODE=openai_compatible"
            )
        if self.llama_mode == "openai_compatible":
            if not self.ai_external_provider_approved:
                raise ValueError("External AI provider has not been approved for this environment")
            is_openrouter = self.llm_api_base is not None and self.llm_api_base.host == "openrouter.ai"
            if is_openrouter:
                if self.llm_api_base.scheme != "https":
                    raise ValueError("OpenRouter must use HTTPS")
                if (
                    self.llm_model != "openai/gpt-5.5"
                    or self.llm_openrouter_provider != "openai/flex"
                ):
                    raise ValueError("OpenRouter model and provider must remain pinned to GPT-5.5 Flex")
                if (
                    self.llm_openrouter_provider is None
                    or self.llm_openrouter_max_prompt_price is None
                    or self.llm_openrouter_max_completion_price is None
                ):
                    raise ValueError(
                        "OpenRouter requires an explicit provider and per-token price caps"
                    )
                budget_backend = self.ai_budget_ledger_backend
                provider_quota_verified = self.ai_openrouter_provider_quota_verified
                provider_rpm_limit = self.ai_openrouter_provider_rpm_limit
                provider_tpm_limit = self.ai_openrouter_provider_tpm_limit
                max_requests_per_minute = self.ai_openrouter_max_requests_per_minute
                budget_path = self.ai_openrouter_budget_path
            else:
                if self.ai_external_provider_name is None:
                    raise ValueError("External AI provider identity is required")
                if (
                    self.ai_external_max_prompt_price_per_million is None
                    or self.ai_external_max_completion_price_per_million is None
                ):
                    raise ValueError("External AI per-token price ceilings are required")
                budget_backend = self.ai_budget_ledger_backend
                provider_quota_verified = self.ai_external_provider_quota_verified
                provider_rpm_limit = self.ai_external_provider_rpm_limit
                provider_tpm_limit = self.ai_external_provider_tpm_limit
                max_requests_per_minute = self.ai_external_max_requests_per_minute
                budget_path = None
                if not provider_quota_verified or not self.ai_external_billing_safety_confirmed:
                    raise ValueError("Verified external provider quota and billing safety are required")

            if budget_backend == "sqlite":
                if self.ai_index_root is None:
                    raise ValueError("SQLite AI budget ledger requires a local AI index directory")
                path = budget_path or (self.ai_index_root / ".openrouter-budget.sqlite3")
                if not path.resolve().is_relative_to(self.ai_index_root.resolve()):
                    raise ValueError("SQLite AI budget ledger must remain under AI_INDEX_ROOT")
            elif self.ai_database_url is None:
                raise ValueError("PostgreSQL AI budget ledger requires AI_DATABASE_URL")

            local_rate_limits_enforced = (
                is_openrouter and self.ai_openrouter_local_rate_limits_enforced
            )
            if is_openrouter and not (provider_quota_verified or local_rate_limits_enforced):
                raise ValueError("OpenRouter requires a verified provider quota or approved local rate limits")
            if provider_quota_verified or local_rate_limits_enforced:
                if provider_rpm_limit is None or provider_tpm_limit is None:
                    raise ValueError("Provider or local quota requires explicit RPM and TPM limits")
                if max_requests_per_minute > provider_rpm_limit:
                    raise ValueError("Local AI RPM exceeds the configured RPM limit")
                prompt_limit = self.llm_context_tokens or 16_384
                completion_limit = self.llama_output_ceiling
                if max_requests_per_minute * (prompt_limit + completion_limit) > provider_tpm_limit:
                    raise ValueError("Local maximum token rate exceeds the configured TPM limit")
        if self.ai_ingestion_backoff_min_seconds > self.ai_ingestion_backoff_max_seconds:
            raise ValueError("AI ingestion backoff minimum must not exceed its maximum")
        if self.llama_mode == "local":
            if self.ai_llm_slots is not None and self.ai_llm_slots > 1:
                raise ValueError("LLAMA_MODE=local supports only 1 slot")
            origin = self.llama_url
            if (
                origin.scheme != "http"
                or origin.host not in {"localhost", "127.0.0.1", "[::1]"}
                or urlsplit(str(origin)).port is None
            ):
                raise ValueError("LLAMA_URL must be a loopback HTTP origin with an explicit port")
            if not all(
                (
                    self.llama_model_path,
                    self.llama_server_path,
                    self.llama_model_repo,
                    self.llama_model_revision,
                    self.llama_model_variant,
                    self.llama_model_sha256,
                )
            ):
                raise ValueError("Local llama mode requires pinned model and executable paths")
            if self.llama_output_ceiling + 64 >= self.llama_context_tokens:
                raise ValueError(
                    "LLAMA_CONTEXT_TOKENS is too small for the configured output ceiling"
                )
        if (
            self.lumi_environment == "production"
            and self.llama_mode == "openai_compatible"
            and self.ai_budget_ledger_backend != "postgres"
        ):
            raise ValueError("Production external AI requires a shared PostgreSQL budget ledger")
        return self

    @property
    def effective_llm_slots(self) -> int:
        if self.llama_mode == "local":
            return 1
        if self.ai_llm_slots is not None:
            return self.ai_llm_slots
        if self.llama_mode == "openai_compatible":
            return min(self.ai_rag_workers, 8)
        return 1
