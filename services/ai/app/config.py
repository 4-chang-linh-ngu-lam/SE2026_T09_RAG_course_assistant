from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from rag.embedding.http_embedding import (
    DEFAULT_EMBEDDING_MODEL,
)
from rag.embedding.http_embedding import (
    _validate_endpoint_url as validate_embedding_endpoint_url,
)
from rag.worker.secret_loader import require_non_default_secret, runtime_secret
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

    core_api_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8000")
    core_service_key: SecretStr | None = Field(default=None, min_length=1)
    ai_internal_service_secret: SecretStr | None = Field(default=None, min_length=1)
    ai_analytics_service_secret: SecretStr | None = Field(default=None, min_length=1)
    ai_index_root: Path | None = None
    ai_storage_mode: Literal["local", "s3"] = "local"
    ai_s3_endpoint_url: AnyHttpUrl | None = None
    ai_s3_bucket: str | None = Field(default=None, min_length=1, max_length=128)
    ai_s3_access_key: SecretStr | None = Field(default=None, min_length=1)
    ai_s3_secret_key: SecretStr | None = Field(default=None, min_length=1)
    ai_s3_read_access_key: SecretStr | None = Field(default=None, min_length=1)
    ai_s3_read_secret_key: SecretStr | None = Field(default=None, min_length=1)
    ai_s3_region: str = Field(default="us-east-1", min_length=1, max_length=64)
    ai_s3_sse: Literal["AES256", "aws:kms"] | None = None
    ai_s3_sse_kms_key_id: str | None = Field(default=None, min_length=1, max_length=256)
    ai_bundle_cache_root: Path | None = None
    ai_embedding_mode: Literal["local_onnx", "http"] = "local_onnx"
    ai_embedding_api_url: str | None = None
    ai_embedding_api_key: SecretStr | None = None
    ai_embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1, max_length=256)
    ai_embedding_dimension: int = Field(default=1024, ge=32, le=8192)
    ai_embedding_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    ai_embedding_max_retries: int = Field(default=3, ge=0, le=10)
    ai_embedding_send_input_type: bool | None = None
    ai_embedding_query_prefix: str = ""
    ai_embedding_passage_prefix: str = ""
    ai_embedding_model_path: Path | None = None
    ai_embedding_tokenizer_path: Path | None = None
    ai_embedding_repo: str | None = None
    ai_embedding_revision: str | None = None
    ai_embedding_variant: str | None = None
    ai_embedding_threads: int = Field(default=2, ge=1, le=16)
    ai_embedding_max_tokens: int = Field(default=512, ge=8, le=8192)
    ai_embedding_batch_size: int = Field(default=4, ge=1, le=128)
    ai_qdrant_url: str | None = None
    ai_qdrant_api_key: SecretStr | None = None
    ai_qdrant_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    ai_qdrant_max_groups: int = Field(default=16, ge=1, le=128)
    ai_qdrant_overfetch_factor: int = Field(default=3, ge=1, le=20)
    ai_qdrant_exact_threshold: int = Field(default=1000, ge=0, le=100000)
    ai_corpus_isolation_timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    ai_indexing_lease_seconds: int = Field(default=60, ge=15, le=600)
    ai_reranker_mode: Literal["disabled", "local_onnx", "http"] = "local_onnx"
    ai_reranker_api_url: str | None = None
    ai_reranker_api_key: SecretStr | None = None
    ai_reranker_model: str = Field(
        default="nvidia/nemotron-3.5-rerank-1b", min_length=1, max_length=256
    )
    ai_reranker_api_format: Literal["nim", "standard"] = "nim"
    ai_reranker_timeout_seconds: float = Field(default=8.0, gt=0, le=60)
    ai_reranker_max_pairs: int = Field(default=64, ge=1, le=256)
    ai_reranker_model_path: Path | None = None
    ai_reranker_tokenizer_path: Path | None = None
    ai_reranker_repo: str | None = None
    ai_reranker_revision: str | None = None
    ai_reranker_variant: str | None = None
    ai_reranker_threads: int = Field(default=2, ge=1, le=16)
    ai_reranker_max_tokens: int = Field(default=512, ge=8, le=8192)
    ai_redis_cache_url: str | None = None
    ai_redis_quota_url: str | None = None
    ai_cache_enabled: bool = False
    ai_cache_ttl_seconds: int = Field(default=1800, ge=10, le=86400)
    ai_cache_share_within_class: bool = False
    ai_quota_enabled: bool = False
    ai_quota_user_rpm: int = Field(default=20, ge=0, le=10000)
    ai_quota_tenant_rpm: int = Field(default=120, ge=0, le=100000)
    ai_quota_tenant_daily: int = Field(default=5000, ge=0, le=10000000)
    ai_llm_cb_failure_threshold: int = Field(default=5, ge=1, le=50)
    ai_llm_cb_cooldown_seconds: float = Field(default=30.0, gt=0, le=600)
    ai_shorthand_probe_enabled: bool = False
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
    llm_model: str = Field(default="deepseek-chat", min_length=1, max_length=128)
    llm_openrouter_provider: str | None = Field(
        default=None, max_length=128, pattern=r"^[a-z0-9-]+(?:/[a-z0-9-]+)*$"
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
        if self.ai_inline_quiz_execution is None:
            self.ai_inline_quiz_execution = self.ai_environment == "local_dev"
        if self.document_mode == "local_dev" and self.ai_environment != "local_dev":
            raise ValueError("Local Document fixtures require AI_ENVIRONMENT=local_dev")
        if self.ai_storage_mode == "s3":
            if not self.ai_s3_bucket:
                raise ValueError("AI_S3_BUCKET is required when AI_STORAGE_MODE=s3")
            allow_local = self.ai_environment == "local_dev"
            if self.ai_s3_access_key is None and not runtime_secret("AI_S3_ACCESS_KEY"):
                raise ValueError("AI_S3_ACCESS_KEY is required when AI_STORAGE_MODE=s3")
            secret_val = (
                self.ai_s3_secret_key.get_secret_value()
                if self.ai_s3_secret_key is not None
                else None
            )
            if secret_val is None:
                require_non_default_secret(
                    "AI_S3_SECRET_KEY", allow_local_default=allow_local
                )
            elif not allow_local and "change-me" in secret_val.lower():
                raise ValueError(
                    "AI_S3_SECRET_KEY placeholder value is forbidden outside local_dev"
                )
        if self.ai_embedding_api_url is not None:
            validate_embedding_endpoint_url(self.ai_embedding_api_url)
        if self.ai_qdrant_url is not None:
            parsed_qdrant = urlsplit(self.ai_qdrant_url.strip())
            if parsed_qdrant.scheme not in {"http", "https"} or not parsed_qdrant.netloc:
                raise ValueError("AI_QDRANT_URL must be a valid http(s) URL")
            self.ai_qdrant_url = self.ai_qdrant_url.strip()
        if self.ai_reranker_api_url is not None:
            self.ai_reranker_api_url = validate_embedding_endpoint_url(
                self.ai_reranker_api_url
            )
        for field_name in ("ai_redis_cache_url", "ai_redis_quota_url"):
            raw_url = getattr(self, field_name)
            if raw_url is not None:
                parsed_redis = urlsplit(raw_url.strip())
                if parsed_redis.scheme not in {"redis", "rediss"} or not parsed_redis.netloc:
                    raise ValueError(f"{field_name.upper()} must be a valid redis(s) URL")
                setattr(self, field_name, raw_url.strip())
        if self.llama_mode == "openai_compatible" and (
            self.llm_api_base is None
            or self.llm_api_key is None
            or not self.llm_api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "LLM_API_BASE and LLM_API_KEY are required when LLAMA_MODE=openai_compatible"
            )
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
