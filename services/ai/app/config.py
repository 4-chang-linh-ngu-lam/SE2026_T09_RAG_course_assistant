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
    ai_cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    ai_environment: Literal["service", "local_dev"] = "service"
    ai_require_external_inference: bool = False

    core_api_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8000")
    core_service_key: SecretStr | None = Field(default=None, min_length=1)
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
            "learning:assessment-policy:check",
        ]
    )
    service_jwt_ttl_seconds: int = Field(default=300, ge=1, le=300)
    service_jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=30)
    cloud_run_iam_auth_enabled: bool = False
    ai_internal_service_secret: SecretStr | None = Field(default=None, min_length=1)
    ai_analytics_service_secret: SecretStr | None = Field(default=None, min_length=1)
    ai_index_root: Path | None = None
    ai_embedding_backend: Literal["local", "external"] = "local"
    ai_embedding_model_path: Path | None = None
    ai_embedding_tokenizer_path: Path | None = None
    ai_embedding_tokenizer_encoding: Literal["cl100k_base"] | None = None
    ai_embedding_repo: str | None = None
    ai_embedding_revision: str | None = None
    ai_embedding_variant: str | None = None
    ai_embedding_threads: int = Field(default=2, ge=1, le=16)
    ai_embedding_max_tokens: int = Field(default=512, ge=8, le=8192)
    ai_embedding_external_endpoint: AnyHttpUrl | None = None
    ai_embedding_external_api_key: SecretStr | None = None
    ai_embedding_external_api_key_file: Path | None = None
    ai_embedding_external_model: str | None = None
    ai_embedding_external_provider: str | None = None
    ai_embedding_external_openrouter_provider: Literal["openai"] | None = None
    ai_embedding_external_dimensions: int | None = Field(default=None, ge=1, le=65536)
    ai_embedding_external_max_request_tokens: int | None = Field(default=None, ge=1)
    ai_embedding_external_price_per_million: Decimal | None = Field(default=None, gt=0)
    ai_embedding_batch_size: int = Field(default=4, ge=1, le=32)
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
    ai_ocr_backend: Literal["disabled", "external"] = "disabled"
    ai_ocr_external_endpoint: AnyHttpUrl | None = None
    ai_ocr_external_api_key: SecretStr | None = None
    ai_ocr_external_api_key_file: Path | None = None
    ai_ocr_external_model: str | None = None
    ai_ocr_external_provider: Literal["openrouter"] | None = None
    ai_ocr_external_openrouter_provider: str = "DeepInfra"
    ai_ocr_external_languages: list[str] = Field(default_factory=lambda: ["vie", "eng"])
    ai_ocr_external_max_image_bytes: int = Field(default=20_000_000, ge=1, le=50_000_000)
    ai_ocr_external_max_prompt_tokens: int = Field(default=20_000, ge=1)
    ai_ocr_external_max_completion_tokens: int = Field(default=4096, ge=1)
    ai_ocr_external_prompt_price_per_million: Decimal = Field(
        default=Decimal("0.075"), gt=0, le=Decimal("2.50")
    )
    ai_ocr_external_completion_price_per_million: Decimal = Field(
        default=Decimal("0.20"), gt=0, le=Decimal("15.00")
    )
    ai_openrouter_budget_usd: Decimal = Field(default=Decimal("2.50"), gt=0, le=Decimal("2.50"))
    ai_openrouter_budget_path: Path | None = None
    ai_budget_ledger_backend: Literal["postgres", "sqlite"] = "postgres"
    lumi_environment: Literal["local_dev", "testing", "production"] = "testing"
    ai_openrouter_max_concurrent_requests: int = Field(default=1, ge=1, le=8)
    ai_openrouter_max_requests_per_minute: int = Field(default=1, ge=1, le=60)
    ai_openrouter_provider_quota_verified: bool = False
    ai_openrouter_local_rate_limits_enforced: bool = False
    ai_openrouter_provider_rpm_limit: int | None = Field(default=None, ge=1)
    ai_openrouter_provider_tpm_limit: int | None = Field(default=None, ge=1)
    ai_openrouter_billing_safety_confirmed: bool = False
    ai_external_provider_approved: bool = False
    ai_quiz_external_verify: Literal["basic", "solver", "batched", "full"] = "batched"

    document_mode: Literal["disabled", "http", "local_dev"] = "disabled"
    document_api_url: AnyHttpUrl | None = None
    document_service_key: SecretStr | None = Field(default=None, min_length=1)
    document_locate_path: str | None = None
    learning_mode: Literal["disabled", "http"] = "disabled"
    learning_api_url: AnyHttpUrl | None = None
    learning_service_key: SecretStr | None = Field(default=None, min_length=1)
    learning_active_assessment_path: str | None = None
    learning_quiz_export_path: str | None = None
    learning_bank_coverage_path: str = "/internal/v1/bank/coverage"
    learning_exam_paper_import_path: str = "/internal/v1/exam-papers/import"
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
    llm_openrouter_service_tier: Literal["auto", "default", "flex", "priority", "scale"] | None = None
    llm_openrouter_max_prompt_price: Decimal | None = Field(default=None, gt=0, le=Decimal("2.50"))
    llm_openrouter_max_completion_price: Decimal | None = Field(
        default=None, gt=0, le=Decimal("15.00")
    )
    llm_context_tokens: int | None = Field(default=None, ge=833, le=131072)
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
    ai_inline_quiz_execution: bool | None = None
    ai_rag_admission_seconds: float = Field(default=3, gt=0, le=30)
    ai_llm_slots: int | None = Field(default=None, ge=1, le=32)
    ai_worker_llm_slots: int | None = Field(default=None, ge=1, le=32)
    ai_max_job_recoveries: int = Field(default=2, ge=1, le=10)
    ai_index_build_max_attempts: int = Field(default=5, ge=1, le=20)
    ai_quiz_job_max_seconds: int = Field(default=1800, ge=60, le=14400)
    ai_sync_quiz_deadline_seconds: float = Field(default=90.0, gt=5, le=300)
    ai_qa_judge_enabled: bool = True
    ai_sentence_id_citations: bool = True
    ai_step_v2_enabled: bool = True
    ai_soft_landing_enabled: bool = True
    ai_global_bm25_enabled: bool = True
    ai_legacy_topic_summary_enabled: bool = False
    ai_turn_deadline_seconds: float = Field(default=25.0, gt=3, le=120)
    # End-to-end budget of the Learning-facing endpoints (explain-mistake, grade-hint).
    # Keep it below Learning's LEARNING_AI_TIMEOUT_SECONDS (25 s), itself below the web's 30 s.
    ai_internal_deadline_seconds: float = Field(default=20.0, ge=3, le=60)
    ai_worker_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    ai_stale_operation_seconds: int = Field(default=300, ge=30, le=3600)
    ai_ingestion_max_file_bytes: int = Field(default=52_428_800, ge=1, le=104_857_600)
    ai_ingestion_timeout_seconds: float = Field(default=120, gt=0, le=300)
    ai_ingestion_backoff_min_seconds: int = Field(default=5, gt=0, le=300)
    ai_ingestion_backoff_max_seconds: int = Field(default=300, gt=0, le=3600)
    ai_ingestion_allow_review_assisted_partial_publish: bool = False
    ai_ingestion_relax_quality_gate: bool = False
    ai_ocr_visual_pages: bool = False
    ai_index_gc_grace_seconds: int = Field(default=86400, ge=600, le=2_592_000)
    ai_index_gc_interval_seconds: int = Field(default=600, ge=60, le=86400)
    ai_max_cached_retrievers: int = Field(default=32, ge=1, le=256)
    ai_max_cached_canonical: int = Field(default=64, ge=1, le=512)
    ai_max_cached_query_vectors: int = Field(default=256, ge=16, le=4096)
    ai_model_idle_unload_seconds: float = Field(default=0.0, ge=0.0, le=86400.0)
    ai_llama_probe_cache_seconds: float = Field(default=30.0, ge=0.0, le=300.0)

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

    @field_validator(
        "document_locate_path",
        "learning_active_assessment_path",
        "learning_quiz_export_path",
        "learning_bank_coverage_path",
        "learning_exam_paper_import_path",
    )
    @classmethod
    def internal_path(cls, path: str | None) -> str | None:
        if path is None:
            return None
        parsed = urlsplit(path)
        if (
            not path.startswith("/internal/")
            or parsed.path != path
            or any(part in {"", ".", ".."} for part in path[1:].split("/"))
            or not all(c.isascii() and (c.isalnum() or c in "/_-") for c in path)
        ):
            raise ValueError("Expected a fixed /internal/... path")
        return path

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
        if self.ai_ingestion_backoff_min_seconds > self.ai_ingestion_backoff_max_seconds:
            raise ValueError("AI ingestion backoff minimum must not exceed its maximum")
        for service, backend in (
            ("embedding", self.ai_embedding_backend),
            ("reranker", self.ai_reranker_backend),
        ):
            if backend != "external":
                continue
            key = getattr(self, f"ai_{service}_external_api_key")
            key_file = getattr(self, f"ai_{service}_external_api_key_file")
            if key_file is not None:
                if key is not None:
                    raise ValueError(f"Configure only one external {service} key source")
                try:
                    value = key_file.read_text(encoding="ascii").strip()
                except (OSError, UnicodeError):
                    raise ValueError(f"External {service} key file is unreadable") from None
                if not value:
                    raise ValueError(f"External {service} key file is empty")
                setattr(self, f"ai_{service}_external_api_key", SecretStr(value))

            endpoint = getattr(self, f"ai_{service}_external_endpoint")
            model = getattr(self, f"ai_{service}_external_model")
            provider = getattr(self, f"ai_{service}_external_provider")
            price = getattr(self, f"ai_{service}_external_price_per_million")
            max_tokens = getattr(self, f"ai_{service}_external_max_request_tokens")
            openrouter_provider = getattr(self, f"ai_{service}_external_openrouter_provider")
            required = (endpoint, getattr(self, f"ai_{service}_external_api_key"), model,
                        provider, price, max_tokens)
            if not all(required):
                raise ValueError(f"External {service} requires explicit endpoint, key, model and limits")
            if endpoint.scheme != "https" or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ValueError(f"External {service} endpoint must be credential-free HTTPS")
            if endpoint.host == "openrouter.ai":
                expected = {
                    "embedding": ("openai/text-embedding-3-small", "openai"),
                    "reranker": ("cohere/rerank-5-fast", "cohere"),
                }[service]
                if (model, openrouter_provider) != expected:
                    raise ValueError(f"OpenRouter {service} model/provider must be explicitly pinned")
            elif openrouter_provider is not None:
                raise ValueError(f"OpenRouter routing is invalid for non-OpenRouter {service}")
            if not self.ai_external_provider_approved:
                raise ValueError("External AI provider approval is required")
            if not self.ai_openrouter_billing_safety_confirmed:
                raise ValueError("External AI billing safety confirmation is required")
            if not (self.ai_openrouter_provider_quota_verified
                    or self.ai_openrouter_local_rate_limits_enforced):
                raise ValueError("External AI requires verified provider quota or enforced local limits")
            if (self.ai_openrouter_provider_rpm_limit is None
                    or self.ai_openrouter_provider_tpm_limit is None
                    or self.ai_openrouter_max_requests_per_minute > self.ai_openrouter_provider_rpm_limit
                    or self.ai_openrouter_max_requests_per_minute * max_tokens > self.ai_openrouter_provider_tpm_limit):
                raise ValueError("External AI rate limits exceed verified provider limits")

        if self.ai_embedding_backend == "external":
            if self.ai_embedding_tokenizer_encoding != "cl100k_base":
                raise ValueError("External OpenAI embeddings require cl100k_base tokenization")
            if self.ai_embedding_external_endpoint.host == "openrouter.ai" and (
                self.ai_embedding_external_dimensions != 1024
            ):
                raise ValueError("OpenRouter embedding dimension must be pinned to 1024")
        if self.ai_reranker_backend == "external" and (
            self.ai_reranker_external_max_documents > 100
        ):
            raise ValueError("External reranker max documents cannot exceed 100")

        if self.ai_ocr_backend == "external":
            if self.ai_ocr_external_api_key_file is not None:
                if self.ai_ocr_external_api_key is not None:
                    raise ValueError("Configure only one external OCR key source")
                try:
                    value = self.ai_ocr_external_api_key_file.read_text(encoding="ascii").strip()
                except (OSError, UnicodeError):
                    raise ValueError("External OCR key file is unreadable") from None
                if not value:
                    raise ValueError("External OCR key file is empty")
                self.ai_ocr_external_api_key = SecretStr(value)
            if not all((
                self.ai_ocr_external_endpoint,
                self.ai_ocr_external_api_key,
                self.ai_ocr_external_model,
                self.ai_ocr_external_provider,
                self.ai_ocr_external_openrouter_provider,
            )):
                raise ValueError("External OCR requires an endpoint, key, model and provider")
            if self.ai_ocr_external_endpoint != AnyHttpUrl(
                "https://openrouter.ai/api/v1/chat/completions"
            ):
                raise ValueError("External OCR must use the pinned OpenRouter endpoint")
            if self.ai_ocr_external_model not in {
                "mistralai/mistral-small-3.2-24b-instruct",
                "mistralai/mistral-large-2512",
                "mistralai/mistral-large-4-0",
                "mistralai/mistral-medium-3-5",
                "google/gemini-3.8-flash",
                "google/gemini-3.7-flash",
            }:
                raise ValueError("External OCR model must match an approved OCR model")
            if self.ai_ocr_external_openrouter_provider not in {
                "DeepInfra",
                "Mistral",
                "Amazon Bedrock",
                "Google",
                "Google AI Studio",
            }:
                raise ValueError("External OCR route must use an approved OpenRouter provider")
            if not self.ai_ocr_external_languages or (
                set(self.ai_ocr_external_languages) - {"vie", "eng"}
                or len(set(self.ai_ocr_external_languages)) != len(self.ai_ocr_external_languages)
            ):
                raise ValueError("External OCR language allowlist must use unique vie/eng codes")
            if not self.ai_external_provider_approved or not self.ai_openrouter_billing_safety_confirmed:
                raise ValueError("External OCR provider and billing approval are required")
            if not (self.ai_openrouter_provider_quota_verified
                    or self.ai_openrouter_local_rate_limits_enforced):
                raise ValueError("External OCR requires verified quota or enforced local limits")
            if (self.ai_openrouter_provider_rpm_limit is None
                    or self.ai_openrouter_provider_tpm_limit is None
                    or self.ai_openrouter_max_requests_per_minute > self.ai_openrouter_provider_rpm_limit
                    or self.ai_openrouter_max_requests_per_minute * (
                        self.ai_ocr_external_max_prompt_tokens
                        + self.ai_ocr_external_max_completion_tokens
                    ) > self.ai_openrouter_provider_tpm_limit):
                raise ValueError("External OCR rate limits exceed provider limits")

        if self.llm_api_key_file is not None:
            if self.llm_api_key is not None:
                raise ValueError("Configure only one of LLM_API_KEY or LLM_API_KEY_FILE")
            try:
                api_key = self.llm_api_key_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise ValueError("LLM_API_KEY_FILE must reference a readable UTF-8 secret file") from None
            if not api_key:
                raise ValueError("LLM_API_KEY_FILE must reference a non-empty secret file")
            self.llm_api_key = SecretStr(api_key)

        if self.ai_inline_quiz_execution is None:
            self.ai_inline_quiz_execution = self.ai_environment == "local_dev"
        if self.document_mode == "local_dev" and self.ai_environment != "local_dev":
            raise ValueError("Local Document fixtures require AI_ENVIRONMENT=local_dev")
        if self.llama_mode == "openai_compatible" and (
            self.llm_api_base is None
            or self.llm_api_key is None
            or not self.llm_api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "LLM_API_BASE and LLM_API_KEY are required when LLAMA_MODE=openai_compatible"
            )
        if self.llama_mode == "openai_compatible":
            if self.llm_api_base.host != "openrouter.ai":
                raise ValueError("External LLM inference must use the approved OpenRouter endpoint")
            if not all((
                self.llm_openrouter_provider,
                self.llm_openrouter_service_tier,
                self.llm_openrouter_max_prompt_price,
                self.llm_openrouter_max_completion_price,
            )):
                raise ValueError("OpenRouter LLM requires a pinned provider and price ceilings")
        if self.llama_mode == "local":
            if self.ai_llm_slots is not None and self.ai_llm_slots > 1:
                raise ValueError("LLAMA_MODE=local supports only 1 slot")
            if self.ai_worker_llm_slots is not None and self.ai_worker_llm_slots > 1:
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
        if self.ai_require_external_inference:
            if not all((
                self.llama_mode == "openai_compatible",
                self.ai_embedding_backend == "external",
                self.ai_reranker_backend == "external",
                self.ai_ocr_backend in {"external", "disabled"},
                self.ai_budget_ledger_backend == "postgres",
                self.ai_database_url is not None,
                self.ai_index_root is not None,
            )):
                raise ValueError("Demo inference must use external APIs and the PostgreSQL budget ledger")
            if any((
                self.llama_model_path,
                self.llama_server_path,
                self.ai_embedding_model_path,
                self.ai_embedding_tokenizer_path,
                self.ai_reranker_model_path,
                self.ai_reranker_tokenizer_path,
            )):
                raise ValueError("Local neural model artifacts are forbidden in external-only demo mode")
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

    @property
    def effective_worker_llm_slots(self) -> int:
        if self.llama_mode == "local":
            return 1
        if self.ai_worker_llm_slots is not None:
            return self.ai_worker_llm_slots
        if self.llama_mode == "openai_compatible":
            return max(1, min(self.ai_background_workers, self.effective_llm_slots // 2))
        return 1
