import asyncio
import ctypes
import gc
import sys
import time
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock
from typing import Any, Literal
from uuid import UUID

import httpx
from rag.embedding.bge_embedding import OnnxBgeM3
from rag.embedding.http_embedding import HttpEmbeddingEncoder
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.rag_generation import LlamaGenerator
from rag.generation.runtime.scheduler import SlotScheduler
from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.persistent import http_encoder_factory
from rag.indexing.qdrant_store import QdrantCorpusIndex
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import TextRetriever
from rag.search.http_reranking import HttpCrossEncoderReranker
from rag.search.text_reranking import OnnxCrossEncoder
from rag.serving.cache_quota import (
    AnswerCache,
    InMemoryQuotaLimiter,
    InMemoryTTLAnswerCache,
    QuotaLimiter,
    RedisAnswerCache,
    RedisQuotaLimiter,
)
from rag.serving.circuit_breaker import ServingCircuitBreaker
from rag.storage.s3 import S3Storage
from rag.worker.secret_loader import runtime_secret

from app.common.errors import AppError
from app.common.logging import logger
from app.config import Settings
from app.modules.tutor.telemetry import TutorTelemetry
from app.runtime.distributed_scheduler import (
    DistributedSlotScheduler,
    PostgresAdvisoryLockBackend,
)
from app.runtime.executor import RagExecutor
from app.runtime.metrics import AiRuntimeMetrics


def trim_process_memory() -> bool:
    """Run Python GC and best-effort glibc malloc_trim(0) on Linux."""
    gc.collect()
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL("libc.so.6")
        return bool(libc.malloc_trim(0))
    except (OSError, AttributeError):
        return False


class CancelRegistry:
    def __init__(self):
        self._lock = Lock()
        self._running: dict[UUID, Event] = {}

    @contextmanager
    def track(self, operation_id: UUID) -> Iterator[Event]:
        with self._lock:
            if operation_id in self._running:
                raise AppError(409)
            cancelled = self._running[operation_id] = Event()
        try:
            yield cancelled
        finally:
            with self._lock:
                self._running.pop(operation_id)

    def cancel(self, operation_id: UUID) -> bool:
        with self._lock:
            event = self._running.get(operation_id)
            if event is None:
                return False
            event.set()
            return True

    def cancel_all(self) -> None:
        with self._lock:
            for event in self._running.values():
                event.set()


class RagRuntime:
    MAX_CACHED_RETRIEVERS = 32
    MAX_CACHED_CANONICAL = 64
    MAX_CACHED_QUERY_VECTORS = 256
    RERANKER_RETRY_BACKOFF_SECONDS = 60.0

    def __init__(
        self,
        settings: Settings,
        *,
        database=None,
        process_role: Literal["api", "worker"] = "api",
    ):
        self.settings = settings
        self.process_role = process_role
        self._corpus_store: S3CorpusStore | None = None
        self._corpus_store_lock = Lock()
        self._qdrant_index: QdrantCorpusIndex | None = None
        self._qdrant_lock = Lock()
        self._embedding_circuit_breaker = ServingCircuitBreaker()
        cb_threshold = getattr(settings, "ai_llm_cb_failure_threshold", 5)
        cb_cooldown = getattr(settings, "ai_llm_cb_cooldown_seconds", 30.0)
        self._llm_circuit_breaker = ServingCircuitBreaker(
            failure_threshold=cb_threshold, recovery_timeout_seconds=cb_cooldown
        )
        self._reranker_circuit_breaker = ServingCircuitBreaker(
            failure_threshold=cb_threshold, recovery_timeout_seconds=cb_cooldown
        )
        self._answer_cache: AnswerCache | None = None
        self._answer_cache_lock = Lock()
        self._redis_cache_client: Any = None
        self._quota_limiter: QuotaLimiter | None = None
        self._quota_limiter_lock = Lock()
        self._redis_quota_client: Any = None
        self._hydration_inflight: dict[str, Lock] = {}
        self._hydration_lock = Lock()
        self.MAX_CACHED_RETRIEVERS = getattr(
            settings, "ai_max_cached_retrievers", self.MAX_CACHED_RETRIEVERS
        )
        self.MAX_CACHED_CANONICAL = getattr(
            settings, "ai_max_cached_canonical", self.MAX_CACHED_CANONICAL
        )
        self.MAX_CACHED_QUERY_VECTORS = getattr(
            settings, "ai_max_cached_query_vectors", self.MAX_CACHED_QUERY_VECTORS
        )
        slots = (
            settings.effective_worker_llm_slots
            if process_role == "worker"
            else settings.effective_llm_slots
        )
        dialect_name = getattr(getattr(getattr(database, "engine", None), "dialect", None), "name", None)
        if database is not None and settings.llama_mode == "local" and dialect_name == "postgresql":
            self.scheduler = DistributedSlotScheduler(
                slots, PostgresAdvisoryLockBackend(database.engine)
            )
        else:
            self.scheduler = SlotScheduler(slots)
        rag_workers = 1 if process_role == "worker" else settings.ai_rag_workers
        retrieval_workers = 1 if process_role == "worker" else max(4, settings.ai_rag_workers)
        self.executor = RagExecutor(rag_workers, settings.ai_rag_admission_seconds)
        self.background_executor = RagExecutor(
            settings.ai_background_workers,
            settings.ai_rag_admission_seconds,
            thread_name_prefix="ai-bg",
        )
        self.index_executor = RagExecutor(
            1, settings.ai_rag_admission_seconds, thread_name_prefix="ai-idx"
        )
        self._retrieval_pool = ThreadPoolExecutor(
            max_workers=retrieval_workers,
            thread_name_prefix="ai-ret",
        )
        self.cancellations = CancelRegistry()
        self._model_ops_active = 0
        self._model_ops_lock = Lock()
        self._pipeline: GroundedTaskPipeline | None = None
        self._pipeline_lock = Lock()
        self._encoder: OnnxBgeM3 | HttpEmbeddingEncoder | None = None
        self._encoder_lock = Lock()
        self._encoder_last_used: float | None = None
        self._reranker: OnnxCrossEncoder | HttpCrossEncoderReranker | None = None
        self._reranker_lock = Lock()
        self._reranker_last_used: float | None = None
        self._reranker_failed_until: float = 0.0
        self._retrievers: OrderedDict[UUID, TextRetriever] = OrderedDict()
        self._retriever_lock = Lock()
        self._source_texts: OrderedDict[UUID, dict[str, str]] = OrderedDict()
        self._source_texts_lock = Lock()
        self._degraded_retrievers: set[UUID] = set()
        self._retriever_inflight: dict[UUID, Lock] = {}
        self._query_vectors: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._query_vector_lock = Lock()
        # version -> (canonical_sha256 the records were parsed from, records). A version's
        # canonical can change in place (held blocks approved), so a known digest wins.
        self._canonical_records: OrderedDict[UUID, tuple[str | None, list[dict]]] = OrderedDict()
        self._canonical_lock = Lock()
        self._cache_last_used: float | None = None
        self._cache_activity_lock = Lock()
        self._quiz_facts: dict[str, list[dict]] = {}
        self._quiz_fact_versions: dict[str, UUID] = {}
        self._quiz_facts_lock = Lock()
        self._rebuild_needed: OrderedDict[UUID, tuple[UUID | None, str]] = OrderedDict()
        self._rebuild_lock = Lock()
        self._llama_probe_lock = Lock()
        self._llama_probe_cache: tuple[float, Literal["connected", "configured"]] | None = None
        # Worker-only index GC state: generation/orphan -> first time seen unreferenced.
        self.index_gc_seen: dict[UUID, float] = {}
        self.index_gc_orphan_seen: dict[str, float] = {}
        self.index_gc_last_run: float | None = None
        self.tutor_telemetry = TutorTelemetry()
        self.metrics = AiRuntimeMetrics()

    @property
    def retrieval_pool(self) -> ThreadPoolExecutor:
        return self._retrieval_pool

    def bundle_cache_root(self) -> Path | None:
        return self.settings.ai_bundle_cache_root or self.settings.ai_index_root

    def corpus_store(self) -> S3CorpusStore | None:
        if self.settings.ai_storage_mode != "s3":
            return None
        with self._corpus_store_lock:
            if self._corpus_store is None:
                settings = self.settings
                if not settings.ai_s3_bucket:
                    raise AppError(503)
                use_read_only = self.process_role == "api"
                if use_read_only and (
                    settings.ai_s3_read_access_key is not None
                    or runtime_secret("AI_S3_READ_ACCESS_KEY")
                ):
                    access_key = (
                        settings.ai_s3_read_access_key.get_secret_value()
                        if settings.ai_s3_read_access_key is not None
                        else runtime_secret("AI_S3_READ_ACCESS_KEY")
                    )
                    secret_key = (
                        settings.ai_s3_read_secret_key.get_secret_value()
                        if settings.ai_s3_read_secret_key is not None
                        else runtime_secret("AI_S3_READ_SECRET_KEY")
                    )
                else:
                    access_key = (
                        settings.ai_s3_access_key.get_secret_value()
                        if settings.ai_s3_access_key is not None
                        else runtime_secret("AI_S3_ACCESS_KEY")
                    )
                    secret_key = (
                        settings.ai_s3_secret_key.get_secret_value()
                        if settings.ai_s3_secret_key is not None
                        else runtime_secret("AI_S3_SECRET_KEY")
                    )
                storage = S3Storage(
                    settings.ai_s3_bucket,
                    endpoint_url=(
                        str(settings.ai_s3_endpoint_url)
                        if settings.ai_s3_endpoint_url is not None
                        else None
                    ),
                    access_key_id=access_key,
                    secret_access_key=secret_key,
                    region_name=settings.ai_s3_region,
                    read_only=use_read_only,
                    capabilities=(
                        {"read", "list"}
                        if use_read_only
                        else {"read", "write", "delete", "list"}
                    ),
                    server_side_encryption=settings.ai_s3_sse,
                    sse_kms_key_id=settings.ai_s3_sse_kms_key_id,
                )
                self._corpus_store = S3CorpusStore(storage)
            return self._corpus_store

    def hydrate_s3_bundle(self, manifest_key: str, manifest_sha256: str) -> Path:
        store = self.corpus_store()
        cache_root = self.bundle_cache_root()
        if store is None or cache_root is None:
            raise AppError(503)
        with self._hydration_lock:
            lock = self._hydration_inflight.get(manifest_sha256)
            if lock is None:
                lock = Lock()
                self._hydration_inflight[manifest_sha256] = lock
        with lock:
            try:
                ref = store.reference_from_manifest(manifest_key, manifest_sha256)
                return store.hydrate_to_cache(ref, cache_root)
            finally:
                with self._hydration_lock:
                    if self._hydration_inflight.get(manifest_sha256) is lock:
                        self._hydration_inflight.pop(manifest_sha256, None)

    def has_canonical_records(self, document_version_id: UUID) -> bool:
        with self._canonical_lock:
            return document_version_id in self._canonical_records

    def canonical_records(
        self, document_version_id: UUID, canonical_sha256: str | None = None
    ) -> list[dict]:
        """Cached records of a version; ``[]`` when absent or parsed from other content.

        With ``canonical_sha256`` (from Document's active grants) a cached entry parsed
        from a different or unknown digest is dropped, so every process, ai-worker
        included, refetches after Document republishes the version.
        """
        with self._canonical_lock:
            entry = self._canonical_records.get(document_version_id)
            if entry is None:
                return []
            stored_sha256, records = entry
            if canonical_sha256 is not None and stored_sha256 != canonical_sha256:
                del self._canonical_records[document_version_id]
                return []
            self._canonical_records.move_to_end(document_version_id)
            result = list(records)
        self._touch_cache_usage()
        return result

    def store_canonical_records(
        self,
        document_version_id: UUID,
        records: list[dict],
        canonical_sha256: str | None = None,
    ) -> None:
        with self._canonical_lock:
            self._canonical_records[document_version_id] = (canonical_sha256, list(records))
            self._canonical_records.move_to_end(document_version_id)
            while len(self._canonical_records) > self.MAX_CACHED_CANONICAL:
                self._canonical_records.popitem(last=False)
        self._touch_cache_usage()

    def evict_canonical_records(self, document_version_id: UUID) -> None:
        with self._canonical_lock:
            self._canonical_records.pop(document_version_id, None)
        with self._quiz_facts_lock:
            to_drop = [
                key
                for key in self._quiz_facts
                if self._quiz_fact_versions.get(key) in (None, document_version_id)
            ]
            for key in to_drop:
                self._quiz_facts.pop(key, None)
                self._quiz_fact_versions.pop(key, None)

    def snapshot_quiz_facts(self, keys: set[str] | None = None) -> dict[str, list[dict]]:
        with self._quiz_facts_lock:
            if keys is None:
                return {k: list(v) for k, v in self._quiz_facts.items()}
            return {k: list(self._quiz_facts[k]) for k in keys if k in self._quiz_facts}

    def update_quiz_facts(
        self,
        entries: dict[str, list[dict]],
        *,
        max_entries: int = 512,
        version_by_key: dict[str, UUID] | None = None,
    ) -> None:
        if not entries:
            return
        with self._quiz_facts_lock:
            for key, facts in entries.items():
                if isinstance(key, str) and isinstance(facts, list):
                    self._quiz_facts[key] = list(facts)
                    if version_by_key and key in version_by_key:
                        self._quiz_fact_versions[key] = version_by_key[key]
            while len(self._quiz_facts) > max_entries:
                oldest = next(iter(self._quiz_facts))
                self._quiz_facts.pop(oldest, None)
                self._quiz_fact_versions.pop(oldest, None)
        self._touch_cache_usage()

    def pipeline(self) -> GroundedTaskPipeline:
        settings = self.settings
        if settings.llama_mode == "disabled":
            raise AppError(503)
        with self._pipeline_lock:
            if self._pipeline is None:
                try:
                    if settings.llama_mode == "openai_compatible":
                        if settings.llm_api_base is None or settings.llm_api_key is None:
                            raise ValueError("LLM_API_BASE and LLM_API_KEY are required")
                        api_context_tokens = (
                            settings.llm_context_tokens
                            if settings.llm_context_tokens is not None
                            else max(settings.llama_context_tokens, 16384)
                        )
                        generator = OpenAICompatibleGenerator(
                            str(settings.llm_api_base),
                            settings.llm_api_key.get_secret_value(),
                            model=settings.llm_model,
                            openrouter_provider=settings.llm_openrouter_provider,
                            context_tokens=api_context_tokens,
                            max_new_tokens=min(settings.llama_output_ceiling, 1024),
                            output_ceiling=settings.llama_output_ceiling,
                            timeout=settings.llama_timeout_seconds,
                            circuit_breaker=self._llm_circuit_breaker,
                        )
                    else:
                        generator = LlamaGenerator(
                            str(settings.llama_url),
                            model_path=settings.llama_model_path,
                            server_path=settings.llama_server_path,
                            provenance={
                                "repo": settings.llama_model_repo,
                                "revision": settings.llama_model_revision,
                                "variant": settings.llama_model_variant,
                                "sha256": settings.llama_model_sha256,
                            },
                            context_tokens=settings.llama_context_tokens,
                            output_ceiling=settings.llama_output_ceiling,
                            timeout=settings.llama_timeout_seconds,
                        )
                except (OSError, ValueError):
                    raise AppError(503) from None
                self._pipeline = GroundedTaskPipeline(generator, scheduler=self.scheduler)
            return self._pipeline

    def _http_reranker_api_key(self) -> str | None:
        config = self.settings
        if getattr(config, "ai_reranker_api_key", None) is not None:
            val = config.ai_reranker_api_key.get_secret_value().strip()
            return val or None
        # Dedicated AI_RERANKER_API_KEY only — intentionally never falls back to LLM_API_KEY.
        return runtime_secret("AI_RERANKER_API_KEY")

    def has_reranker_config(self) -> bool:
        config = self.settings
        mode = getattr(config, "ai_reranker_mode", "local_onnx")
        if mode == "disabled":
            return False
        if mode == "http":
            return bool(
                getattr(config, "ai_reranker_api_url", None)
                and getattr(config, "ai_reranker_model", None)
            )
        return all(
            (
                config.ai_reranker_model_path,
                config.ai_reranker_tokenizer_path,
                config.ai_reranker_repo,
                config.ai_reranker_revision,
                config.ai_reranker_variant,
            )
        )

    def reranker(self) -> OnnxCrossEncoder | HttpCrossEncoderReranker | None:
        if not self.has_reranker_config():
            return None
        config = self.settings
        mode = getattr(config, "ai_reranker_mode", "local_onnx")
        with self._reranker_lock:
            if self._reranker is None:
                try:
                    if mode == "http":
                        self._reranker = HttpCrossEncoderReranker(
                            url=config.ai_reranker_api_url,
                            model=config.ai_reranker_model,
                            api_key=self._http_reranker_api_key(),
                            api_format=config.ai_reranker_api_format,
                            timeout_s=config.ai_reranker_timeout_seconds,
                            max_pairs=config.ai_reranker_max_pairs,
                            max_tokens=config.ai_reranker_max_tokens,
                            circuit_breaker=self._reranker_circuit_breaker,
                        )
                    else:
                        self._reranker = OnnxCrossEncoder(
                            config.ai_reranker_model_path,
                            config.ai_reranker_tokenizer_path,
                            provenance={
                                "repo": config.ai_reranker_repo,
                                "revision": config.ai_reranker_revision,
                                "variant": config.ai_reranker_variant,
                            },
                            threads=config.ai_reranker_threads,
                            max_tokens=config.ai_reranker_max_tokens,
                        )
                except (ImportError, OSError, ValueError, RuntimeError):
                    raise AppError(503) from None
            self._reranker_last_used = time.monotonic()
            return self._reranker

    def try_reranker(self) -> OnnxCrossEncoder | HttpCrossEncoderReranker | None:
        with self._reranker_lock:
            if (
                self._reranker is None
                and self.has_reranker_config()
                and time.monotonic() < self._reranker_failed_until
            ):
                return None
        try:
            reranker = self.reranker()
        except AppError as exc:
            if exc.status_code != 503:
                raise
            with self._reranker_lock:
                self._reranker_failed_until = time.monotonic() + self.RERANKER_RETRY_BACKOFF_SECONDS
            return None
        with self._reranker_lock:
            self._reranker_failed_until = 0.0
        return reranker

    def _touch_model_usage(self, *, has_reranker: bool) -> None:
        now = time.monotonic()
        with self._encoder_lock:
            if self._encoder is not None:
                self._encoder_last_used = now
        if has_reranker:
            with self._reranker_lock:
                if self._reranker is not None:
                    self._reranker_last_used = now

    def store_retriever(self, generation_id: UUID, loaded: TextRetriever) -> None:
        with self._retriever_lock:
            self._retrievers[generation_id] = loaded
            self._retrievers.move_to_end(generation_id)
            if getattr(loaded, "reranker", None) is None and self.has_reranker_config():
                self._degraded_retrievers.add(generation_id)
            else:
                self._degraded_retrievers.discard(generation_id)
            while len(self._retrievers) > self.MAX_CACHED_RETRIEVERS:
                evicted_id, _ = self._retrievers.popitem(last=False)
                self._degraded_retrievers.discard(evicted_id)
        self._touch_model_usage(has_reranker=getattr(loaded, "reranker", None) is not None)

    def cached_retriever(self, generation_id: UUID) -> TextRetriever | None:
        """Return already-loaded retriever without loading models or disk artifacts."""
        with self._retriever_lock:
            loaded = self._retrievers.get(generation_id)
            if loaded is not None:
                self._retrievers.move_to_end(generation_id)
            return loaded

    def retriever(
        self,
        generation_id: UUID,
        path: Path,
        *,
        encoder,
        dense_backend=None,
        load_vectors: bool | None = None,
    ) -> TextRetriever:
        """Load published corpora; callers must prefilter retrieval with current grants."""
        check_recovery = False
        cached_hit: TextRetriever | None = None
        with self._retriever_lock:
            loaded = self._retrievers.get(generation_id)
            if loaded is not None:
                if generation_id in self._degraded_retrievers:
                    check_recovery = True
                else:
                    self._retrievers.move_to_end(generation_id)
                    cached_hit = loaded
        if cached_hit is not None:
            self._touch_model_usage(has_reranker=getattr(cached_hit, "reranker", None) is not None)
            return cached_hit
        recovered_reranker = self.try_reranker() if check_recovery else None
        if check_recovery and recovered_reranker is None:
            with self._retriever_lock:
                loaded = self._retrievers.get(generation_id)
                if loaded is not None:
                    self._retrievers.move_to_end(generation_id)
                    cached_hit = loaded
            if cached_hit is not None:
                self._touch_model_usage(
                    has_reranker=getattr(cached_hit, "reranker", None) is not None
                )
                return cached_hit
        with self._retriever_lock:
            if check_recovery and recovered_reranker is not None:
                self._retrievers.pop(generation_id, None)
                self._degraded_retrievers.discard(generation_id)
            else:
                loaded = self._retrievers.get(generation_id)
                if loaded is not None and generation_id not in self._degraded_retrievers:
                    self._retrievers.move_to_end(generation_id)
                    cached_hit = loaded
            if cached_hit is None:
                load_lock = self._retriever_inflight.get(generation_id)
                if load_lock is None:
                    load_lock = Lock()
                    self._retriever_inflight[generation_id] = load_lock
        if cached_hit is not None:
            self._touch_model_usage(has_reranker=getattr(cached_hit, "reranker", None) is not None)
            return cached_hit
        with load_lock:
            with self._retriever_lock:
                loaded = self._retrievers.get(generation_id)
                if loaded is not None and generation_id not in self._degraded_retrievers:
                    self._retrievers.move_to_end(generation_id)
                    cached_hit = loaded
            if cached_hit is not None:
                self._touch_model_usage(
                    has_reranker=getattr(cached_hit, "reranker", None) is not None
                )
                return cached_hit
            try:
                reranker = (
                    recovered_reranker
                    if recovered_reranker is not None
                    else self.try_reranker()
                )
                loaded, _, _ = load_retriever(
                    path,
                    encoder=encoder,
                    reranker=reranker,
                    dense_backend=dense_backend,
                    load_vectors=load_vectors,
                )
                self.store_retriever(generation_id, loaded)
                return loaded
            finally:
                with self._retriever_lock:
                    if self._retriever_inflight.get(generation_id) is load_lock:
                        self._retriever_inflight.pop(generation_id, None)

    def has_embedding_config(self) -> bool:
        config = self.settings
        root = (
            self.bundle_cache_root()
            if getattr(config, "ai_storage_mode", "local") == "s3"
            else config.ai_index_root
        )
        if root is None:
            return False
        if getattr(config, "ai_embedding_mode", "local_onnx") == "http":
            return bool(config.ai_embedding_api_url and config.ai_embedding_model)
        return all(
            (
                config.ai_embedding_model_path,
                config.ai_embedding_tokenizer_path,
                config.ai_embedding_repo,
                config.ai_embedding_revision,
                config.ai_embedding_variant,
            )
        )

    def _http_embedding_api_key(self) -> str | None:
        config = self.settings
        if config.ai_embedding_api_key is not None:
            val = config.ai_embedding_api_key.get_secret_value().strip()
            return val or None
        # Dedicated AI_EMBEDDING_API_KEY only — intentionally never falls back to LLM_API_KEY.
        return runtime_secret("AI_EMBEDDING_API_KEY")

    def encoder_factory_spec(self):
        """Return a picklable (factory, kwargs) tuple for isolated HTTP builds, else (None, None)."""
        config = self.settings
        if getattr(config, "ai_embedding_mode", "local_onnx") != "http":
            return None, None
        enc = self._encoder
        if enc is not None and (
            not isinstance(enc, HttpEmbeddingEncoder) or enc._transport is not None
        ):
            return None, None
        if not config.ai_embedding_api_url or not config.ai_embedding_model:
            return None, None
        return http_encoder_factory, {
            "endpoint_url": config.ai_embedding_api_url,
            "model": config.ai_embedding_model,
            "api_key": self._http_embedding_api_key(),
            "dimension": config.ai_embedding_dimension,
            "max_tokens": config.ai_embedding_max_tokens,
            "timeout_s": config.ai_embedding_timeout_seconds,
            "max_retries": config.ai_embedding_max_retries,
            "send_input_type": config.ai_embedding_send_input_type,
            "query_prefix": config.ai_embedding_query_prefix,
            "passage_prefix": config.ai_embedding_passage_prefix,
        }

    def qdrant_index(self) -> QdrantCorpusIndex | None:
        with self._qdrant_lock:
            if self._qdrant_index is not None:
                return self._qdrant_index
            url = getattr(self.settings, "ai_qdrant_url", None)
            if not url:
                return None
            if self._qdrant_index is None:
                from qdrant_client import QdrantClient

                api_key = (
                    self.settings.ai_qdrant_api_key.get_secret_value()
                    if self.settings.ai_qdrant_api_key is not None
                    else runtime_secret("AI_QDRANT_API_KEY")
                )
                client = QdrantClient(
                    url=url,
                    api_key=api_key,
                    timeout=self.settings.ai_qdrant_timeout_seconds,
                    check_compatibility=False,
                )
                self._qdrant_index = QdrantCorpusIndex(
                    client,
                    max_groups=self.settings.ai_qdrant_max_groups,
                    overfetch_factor=self.settings.ai_qdrant_overfetch_factor,
                    exact_threshold=self.settings.ai_qdrant_exact_threshold,
                )
            return self._qdrant_index

    def encoder(self) -> OnnxBgeM3 | HttpEmbeddingEncoder:
        config = self.settings
        with self._encoder_lock:
            if self._encoder is None:
                if getattr(config, "ai_embedding_mode", "local_onnx") == "http":
                    if not config.ai_embedding_api_url or not config.ai_embedding_model:
                        raise AppError(503)
                    try:
                        self._encoder = HttpEmbeddingEncoder(
                            endpoint_url=config.ai_embedding_api_url,
                            model=config.ai_embedding_model,
                            api_key=self._http_embedding_api_key(),
                            dimension=config.ai_embedding_dimension,
                            max_tokens=config.ai_embedding_max_tokens,
                            timeout_s=config.ai_embedding_timeout_seconds,
                            max_retries=config.ai_embedding_max_retries,
                            send_input_type=config.ai_embedding_send_input_type,
                            query_prefix=config.ai_embedding_query_prefix,
                            passage_prefix=config.ai_embedding_passage_prefix,
                            circuit_breaker=self._embedding_circuit_breaker,
                        )
                    except (ImportError, OSError, ValueError, RuntimeError):
                        raise AppError(503) from None
                else:
                    if not all(
                        (
                            config.ai_embedding_model_path,
                            config.ai_embedding_tokenizer_path,
                            config.ai_embedding_repo,
                            config.ai_embedding_revision,
                            config.ai_embedding_variant,
                        )
                    ):
                        raise AppError(503)
                    try:
                        self._encoder = OnnxBgeM3(
                            config.ai_embedding_model_path,
                            config.ai_embedding_tokenizer_path,
                            provenance={
                                "repo": config.ai_embedding_repo,
                                "revision": config.ai_embedding_revision,
                                "variant": config.ai_embedding_variant,
                            },
                            threads=config.ai_embedding_threads,
                            max_tokens=config.ai_embedding_max_tokens,
                        )
                    except (ImportError, OSError, ValueError, RuntimeError):
                        raise AppError(503) from None
            self._encoder_last_used = time.monotonic()
            return self._encoder

    @contextmanager
    def hold_models(self) -> Iterator[None]:
        with self._model_ops_lock:
            self._model_ops_active += 1
        try:
            yield
        finally:
            with self._model_ops_lock:
                self._model_ops_active -= 1

    def _model_ops_count(self) -> int:
        with self._model_ops_lock:
            return self._model_ops_active

    def _touch_cache_usage(self) -> None:
        with self._cache_activity_lock:
            self._cache_last_used = time.monotonic()

    def get_source_texts(self, generation_id: UUID) -> dict[str, str] | None:
        with self._source_texts_lock:
            sources = self._source_texts.get(generation_id)
            if sources is None:
                return None
            self._source_texts.move_to_end(generation_id)
            result = dict(sources)
        self._touch_cache_usage()
        return result

    def store_source_texts(self, generation_id: UUID, sources: dict[str, str]) -> None:
        with self._source_texts_lock:
            self._source_texts[generation_id] = dict(sources)
            self._source_texts.move_to_end(generation_id)
            while len(self._source_texts) > self.MAX_CACHED_RETRIEVERS:
                self._source_texts.popitem(last=False)
        self._touch_cache_usage()

    def is_busy(self) -> bool:
        if (
            self.executor.active_count > 0
            or self.index_executor.active_count > 0
            or self._model_ops_count() > 0
        ):
            return True
        with self._retriever_lock:
            return bool(self._retriever_inflight)

    def maybe_unload_idle_models(
        self, *, idle_seconds: float | None = None, now: float | None = None
    ) -> dict[str, bool]:
        threshold = (
            getattr(self.settings, "ai_model_idle_unload_seconds", 0.0)
            if idle_seconds is None
            else idle_seconds
        )
        if threshold <= 0 or self.is_busy():
            return {"encoder": False, "reranker": False}
        current = time.monotonic() if now is None else now
        unloaded_encoder = False
        unloaded_reranker = False
        with self._encoder_lock, self._reranker_lock, self._retriever_lock:
            if (
                self._retriever_inflight
                or self.executor.active_count > 0
                or self.index_executor.active_count > 0
                or self._model_ops_count() > 0
            ):
                return {"encoder": False, "reranker": False}
            if self._encoder is not None:
                if self._encoder_last_used is None:
                    self._encoder_last_used = current
                elif current - self._encoder_last_used >= threshold:
                    self._encoder = None
                    self._encoder_last_used = None
                    # TextRetriever holds a strong reference to encoder; clear cached
                    # retrievers so GC can reclaim the ONNX session cleanly.
                    self._retrievers.clear()
                    self._degraded_retrievers.clear()
                    unloaded_encoder = True
            if self._reranker is not None:
                if self._reranker_last_used is None:
                    self._reranker_last_used = current
                elif current - self._reranker_last_used >= threshold:
                    self._reranker = None
                    self._reranker_last_used = None
                    drop_ids = [
                        gid
                        for gid, retriever in self._retrievers.items()
                        if getattr(retriever, "reranker", None) is not None
                    ]
                    for gid in drop_ids:
                        self._retrievers.pop(gid, None)
                        self._degraded_retrievers.discard(gid)
                    unloaded_reranker = True
        with self._cache_activity_lock:
            if unloaded_encoder or (
                self._cache_last_used is not None
                and current - self._cache_last_used >= threshold
            ):
                clear_caches = True
                self._cache_last_used = None
            else:
                clear_caches = False
        if clear_caches:
            with self._source_texts_lock:
                self._source_texts.clear()
            with self._canonical_lock:
                self._canonical_records.clear()
            with self._query_vector_lock:
                self._query_vectors.clear()
            with self._quiz_facts_lock:
                self._quiz_facts.clear()
                self._quiz_fact_versions.clear()
            from app.modules.tutor.canonical_fallback import clear_canonical_term_cache

            clear_canonical_term_cache()
        if unloaded_encoder or unloaded_reranker or clear_caches:
            trim_process_memory()
        if unloaded_encoder or unloaded_reranker:
            logger.info("idle_models_unloaded")
        return {"encoder": unloaded_encoder, "reranker": unloaded_reranker}

    def evict_retriever(self, generation_id: UUID) -> None:
        with self._retriever_lock:
            self._retrievers.pop(generation_id, None)
            self._degraded_retrievers.discard(generation_id)
        with self._source_texts_lock:
            self._source_texts.pop(generation_id, None)

    def try_encoder(self) -> OnnxBgeM3 | HttpEmbeddingEncoder | None:
        try:
            return self.encoder()
        except AppError as exc:
            if exc.status_code == 503:
                return None
            raise

    def mark_index_needs_rebuild(
        self,
        document_version_id: UUID,
        document_id: UUID | None = None,
        *,
        reason: str = "INDEX_NEEDS_REBUILD",
    ) -> None:
        with self._rebuild_lock:
            self._rebuild_needed[document_version_id] = (document_id, reason)
            self._rebuild_needed.move_to_end(document_version_id)
            while len(self._rebuild_needed) > self.MAX_CACHED_CANONICAL:
                self._rebuild_needed.popitem(last=False)

    def clear_index_needs_rebuild(self, document_version_id: UUID) -> None:
        with self._rebuild_lock:
            self._rebuild_needed.pop(document_version_id, None)

    def versions_needing_rebuild(self) -> dict[UUID, tuple[UUID | None, str]]:
        with self._rebuild_lock:
            return dict(self._rebuild_needed)

    def get_query_vectors(self, profile: str, queries: Iterable[str]) -> dict[tuple[str, str], Any]:
        out: dict[tuple[str, str], Any] = {}
        with self._query_vector_lock:
            for key in queries:
                cache_key = (profile, key)
                vec = self._query_vectors.get(cache_key)
                if vec is not None:
                    self._query_vectors.move_to_end(cache_key)
                    out[cache_key] = vec
        if out:
            self._touch_cache_usage()
        return out

    def store_query_vectors(self, entries: dict[tuple[str, str], Any]) -> None:
        if not entries:
            return
        with self._query_vector_lock:
            for key, vec in entries.items():
                self._query_vectors[key] = vec
                self._query_vectors.move_to_end(key)
            while len(self._query_vectors) > self.MAX_CACHED_QUERY_VECTORS:
                self._query_vectors.popitem(last=False)
        self._touch_cache_usage()

    def answer_cache(self) -> AnswerCache | None:
        if not getattr(self.settings, "ai_cache_enabled", False):
            return None
        with self._answer_cache_lock:
            if self._answer_cache is None:
                ttl = int(getattr(self.settings, "ai_cache_ttl_seconds", 1800))
                url = getattr(self.settings, "ai_redis_cache_url", None)
                if url:
                    import redis

                    client = redis.Redis.from_url(
                        url,
                        socket_connect_timeout=float(
                            getattr(self.settings, "ai_dependency_timeout_seconds", 3.0)
                        ),
                        socket_timeout=float(
                            getattr(self.settings, "ai_dependency_timeout_seconds", 3.0)
                        ),
                    )
                    self._redis_cache_client = client
                    self._answer_cache = RedisAnswerCache(client, ttl_seconds=ttl)
                else:
                    self._answer_cache = InMemoryTTLAnswerCache(ttl_seconds=ttl)
            return self._answer_cache

    def quota_limiter(self) -> QuotaLimiter | None:
        if not getattr(self.settings, "ai_quota_enabled", False):
            return None
        with self._quota_limiter_lock:
            if self._quota_limiter is None:
                url = getattr(self.settings, "ai_redis_quota_url", None)
                user_rpm = int(getattr(self.settings, "ai_quota_user_rpm", 20))
                tenant_rpm = int(getattr(self.settings, "ai_quota_tenant_rpm", 120))
                tenant_daily = int(getattr(self.settings, "ai_quota_tenant_daily", 5000))
                if url:
                    import redis

                    client = redis.Redis.from_url(
                        url,
                        socket_connect_timeout=float(
                            getattr(self.settings, "ai_dependency_timeout_seconds", 3.0)
                        ),
                        socket_timeout=float(
                            getattr(self.settings, "ai_dependency_timeout_seconds", 3.0)
                        ),
                    )
                    self._redis_quota_client = client
                    self._quota_limiter = RedisQuotaLimiter(
                        client,
                        tenant_rpm=tenant_rpm,
                        tenant_daily=tenant_daily,
                        user_rpm=user_rpm,
                    )
                else:
                    self._quota_limiter = InMemoryQuotaLimiter(
                        tenant_rpm=tenant_rpm,
                        tenant_daily=tenant_daily,
                        user_rpm=user_rpm,
                    )
            return self._quota_limiter

    def probe_data_plane(self) -> None:
        """Fail closed if an enabled S3, Qdrant, or Redis dependency is unreachable."""
        try:
            if getattr(self.settings, "ai_storage_mode", "local") == "s3":
                store = self.corpus_store()
                if store is None:
                    raise AppError(503)
                store.storage.client.head_bucket(Bucket=store.storage.bucket)
            if getattr(self.settings, "ai_qdrant_url", None):
                qdrant = self.qdrant_index()
                if qdrant is None:
                    raise AppError(503)
                qdrant.client.get_collections()
            if getattr(self.settings, "ai_cache_enabled", False) and getattr(
                self.settings, "ai_redis_cache_url", None
            ):
                self.answer_cache()
                if self._redis_cache_client is None or not self._redis_cache_client.ping():
                    raise AppError(503)
            if getattr(self.settings, "ai_quota_enabled", False) and getattr(
                self.settings, "ai_redis_quota_url", None
            ):
                self.quota_limiter()
                if self._redis_quota_client is None or not self._redis_quota_client.ping():
                    raise AppError(503)
        except AppError:
            raise
        except Exception as exc:
            raise AppError(503) from exc

    async def probe_llama(
        self, client: httpx.AsyncClient, *, use_cache: bool = False
    ) -> Literal["connected", "configured", "disabled"]:
        if self.settings.llama_mode == "disabled":
            return "disabled"
        ttl = float(getattr(self.settings, "ai_llama_probe_cache_seconds", 30.0))
        if use_cache and self.settings.llama_mode == "openai_compatible" and ttl > 0:
            now = time.monotonic()
            with self._llama_probe_lock:
                cached = self._llama_probe_cache
            if cached is not None and now < cached[0]:
                return cached[1]
        try:
            if self.settings.llama_mode == "openai_compatible":
                base, key = self.settings.llm_api_base, self.settings.llm_api_key
                if base is None or key is None or not key.get_secret_value().strip():
                    raise AppError(503)
                base_url = str(base).rstrip("/").removesuffix("/chat/completions")
                response = await client.get(
                    f"{base_url}/models",
                    headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                    follow_redirects=False,
                )
                status: Literal["connected", "configured"] | None = None
                if response.status_code in {404, 405}:
                    status = "configured"
                elif response.status_code == 200:
                    payload = response.json()
                    if (
                        isinstance(payload, dict)
                        and isinstance(payload.get("data"), list)
                        and payload["data"]
                    ):
                        status = "connected"
                if status is not None:
                    if use_cache and ttl > 0:
                        with self._llama_probe_lock:
                            self._llama_probe_cache = (time.monotonic() + ttl, status)
                    return status
                raise AppError(503)
            response = await client.get(f"{str(self.settings.llama_url).rstrip('/')}/health")
            if response.status_code == 200 and response.json() == {"status": "ok"}:
                return "connected"
        except (httpx.HTTPError, ValueError, AppError):
            pass
        if self.settings.llama_mode == "openai_compatible":
            with self._llama_probe_lock:
                self._llama_probe_cache = None
        raise AppError(503)

    async def close(self) -> None:
        self.cancellations.cancel_all()
        try:
            await asyncio.gather(
                self.executor.close(),
                self.background_executor.close(),
                self.index_executor.close(),
                asyncio.to_thread(self._retrieval_pool.shutdown, wait=True, cancel_futures=True),
            )
        finally:
            if self._pipeline is not None and hasattr(self._pipeline.generator, "close"):
                self._pipeline.generator.close()
            if hasattr(self.scheduler, "close"):
                self.scheduler.close()
            with self._qdrant_lock:
                if self._qdrant_index is not None and hasattr(self._qdrant_index.client, "close"):
                    self._qdrant_index.client.close()
                self._qdrant_index = None
            with self._answer_cache_lock:
                if self._redis_cache_client is not None and hasattr(self._redis_cache_client, "close"):
                    self._redis_cache_client.close()
                self._redis_cache_client = None
                self._answer_cache = None
            with self._quota_limiter_lock:
                if self._redis_quota_client is not None and hasattr(self._redis_quota_client, "close"):
                    self._redis_quota_client.close()
                self._redis_quota_client = None
                self._quota_limiter = None
            with self._encoder_lock, self._reranker_lock, self._retriever_lock:
                self._encoder = None
                self._encoder_last_used = None
                self._reranker = None
                self._reranker_last_used = None
                self._retrievers.clear()
                self._degraded_retrievers.clear()
            with self._source_texts_lock:
                self._source_texts.clear()
            with self._canonical_lock:
                self._canonical_records.clear()
            with self._query_vector_lock:
                self._query_vectors.clear()
            trim_process_memory()
