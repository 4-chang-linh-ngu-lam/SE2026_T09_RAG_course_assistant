import asyncio
import ctypes
import gc
import sys
import time
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Lock
from typing import Any, Literal
from uuid import UUID

import httpx
from rag.chunking.token_budget import TiktokenCounter
from rag.embedding.bge_embedding import OnnxBgeM3
from rag.embedding.external_embedding import ExternalEmbedding
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.rag_generation import LlamaGenerator
from rag.generation.runtime.scheduler import SlotScheduler
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import TextRetriever
from rag.search.external_reranker import ExternalReranker
from rag.search.text_reranking import OnnxCrossEncoder

from app.common.errors import AppError
from app.common.logging import logger
from app.config import Settings
from app.modules.tutor.telemetry import TutorTelemetry
from app.runtime.distributed_scheduler import (
    DistributedSlotScheduler,
    PostgresAdvisoryLockBackend,
)
from app.runtime.executor import RagExecutor
from app.runtime.openrouter_budget import OpenRouterBudget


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
        external_budget: OpenRouterBudget | None = None,
    ):
        self.settings = settings
        self.external_budget = external_budget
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
        self._encoder: OnnxBgeM3 | ExternalEmbedding | None = None
        self._encoder_lock = Lock()
        self._encoder_last_used: float | None = None
        self._reranker: OnnxCrossEncoder | ExternalReranker | None = None
        self._reranker_lock = Lock()
        self._reranker_last_used: float | None = None
        self._reranker_failed_until = 0.0
        self._external_ocr = None
        self._external_ocr_lock = Lock()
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
        # Worker-only index GC state: generation -> first time seen unreferenced.
        self.index_gc_seen: dict[UUID, float] = {}
        self.index_gc_last_run: float | None = None
        self.tutor_telemetry = TutorTelemetry()

    @property
    def retrieval_pool(self) -> ThreadPoolExecutor:
        return self._retrieval_pool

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
                        if (
                            settings.llm_api_base is None
                            or settings.llm_api_key is None
                            or settings.llm_openrouter_provider is None
                            or settings.llm_openrouter_service_tier is None
                            or settings.llm_openrouter_max_prompt_price is None
                            or settings.llm_openrouter_max_completion_price is None
                            or self.external_budget is None
                        ):
                            raise ValueError("A budgeted OpenRouter LLM configuration is required")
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
                            openrouter_service_tier=settings.llm_openrouter_service_tier,
                            context_tokens=api_context_tokens,
                            max_new_tokens=min(settings.llama_output_ceiling, 1024),
                            output_ceiling=settings.llama_output_ceiling,
                            timeout=settings.llama_timeout_seconds,
                            openrouter_max_price={
                                "prompt": float(settings.llm_openrouter_max_prompt_price),
                                "completion": float(settings.llm_openrouter_max_completion_price),
                            },
                            budget_guard=self.external_budget,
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

    def has_reranker_config(self) -> bool:
        config = self.settings
        if config.ai_reranker_backend == "external":
            return bool(
                self.external_budget
                and config.ai_reranker_external_endpoint
                and config.ai_reranker_external_api_key
                and config.ai_reranker_external_model
                and config.ai_reranker_external_provider
                and config.ai_reranker_external_max_request_tokens
                and config.ai_reranker_external_price_per_million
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

    def reranker(self) -> OnnxCrossEncoder | ExternalReranker | None:
        config = self.settings
        with self._reranker_lock:
            if self._reranker is None:
                if config.ai_reranker_backend == "external":
                    if self.external_budget is None or not self.has_reranker_config():
                        raise AppError(503)
                    try:
                        self._reranker = ExternalReranker(
                            endpoint=str(config.ai_reranker_external_endpoint),
                            api_key=config.ai_reranker_external_api_key.get_secret_value(),
                            model=config.ai_reranker_external_model,
                            provider=config.ai_reranker_external_provider,
                            max_request_tokens=config.ai_reranker_external_max_request_tokens,
                            max_documents=config.ai_reranker_external_max_documents,
                            price_per_million=config.ai_reranker_external_price_per_million,
                            budget=self.external_budget,
                            openrouter_provider=config.ai_reranker_external_openrouter_provider,
                        )
                    except (ImportError, OSError, ValueError, RuntimeError, AttributeError):
                        raise AppError(503) from None
                else:
                    if not self.has_reranker_config():
                        return None
                    try:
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

    def try_reranker(self) -> OnnxCrossEncoder | ExternalReranker | None:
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

    def external_ocr_backend(self):
        if self.settings.ai_ocr_backend != "external":
            return None
        with self._external_ocr_lock:
            if self._external_ocr is None:
                config = self.settings
                if self.external_budget is None or config.ai_ocr_external_api_key is None:
                    raise AppError(503)
                try:
                    if find_spec("idp") is None:
                        idp_root = Path(__file__).resolve().parents[3] / "rag"
                        if not (idp_root / "idp").is_dir():
                            raise ImportError("IDP package is unavailable")
                        sys.path.insert(0, str(idp_root))
                    from idp.backends.openrouter_mistral_ocr import OpenRouterMistralOCRBackend

                    self._external_ocr = OpenRouterMistralOCRBackend(
                        endpoint=str(config.ai_ocr_external_endpoint),
                        api_key=config.ai_ocr_external_api_key.get_secret_value(),
                        model=config.ai_ocr_external_model,
                        provider=config.ai_ocr_external_provider,
                        languages=tuple(config.ai_ocr_external_languages),
                        max_image_bytes=config.ai_ocr_external_max_image_bytes,
                        budget=self.external_budget,
                        openrouter_provider=config.ai_ocr_external_openrouter_provider,
                        prompt_price_per_million=config.ai_ocr_external_prompt_price_per_million,
                        completion_price_per_million=config.ai_ocr_external_completion_price_per_million,
                        max_prompt_tokens=config.ai_ocr_external_max_prompt_tokens,
                        max_completion_tokens=config.ai_ocr_external_max_completion_tokens,
                    )
                except (ImportError, OSError, TypeError, ValueError):
                    raise AppError(503) from None
            return self._external_ocr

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

    def retriever(self, generation_id: UUID, path: Path, *, encoder) -> TextRetriever:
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
                loaded, _, _ = load_retriever(path, encoder=encoder, reranker=reranker)
                self.store_retriever(generation_id, loaded)
                return loaded
            finally:
                with self._retriever_lock:
                    if self._retriever_inflight.get(generation_id) is load_lock:
                        self._retriever_inflight.pop(generation_id, None)

    def has_embedding_config(self) -> bool:
        config = self.settings
        if config.ai_embedding_backend == "external":
            return (
                config.ai_index_root is not None
                and config.ai_embedding_tokenizer_encoding is not None
                and config.ai_embedding_external_endpoint is not None
                and config.ai_embedding_external_api_key is not None
                and config.ai_embedding_external_model is not None
                and config.ai_embedding_external_provider is not None
                and config.ai_embedding_external_dimensions is not None
                and config.ai_embedding_external_max_request_tokens is not None
                and config.ai_embedding_external_price_per_million is not None
                and self.external_budget is not None
            )
        return config.ai_index_root is not None and all(
            (
                config.ai_embedding_model_path,
                config.ai_embedding_tokenizer_path,
                config.ai_embedding_repo,
                config.ai_embedding_revision,
                config.ai_embedding_variant,
            )
        )

    def encoder(self) -> OnnxBgeM3 | ExternalEmbedding:
        config = self.settings
        with self._encoder_lock:
            if self._encoder is None:
                if config.ai_embedding_backend == "external":
                    if not self.has_embedding_config() or self.external_budget is None:
                        raise AppError(503)
                    try:
                        self._encoder = ExternalEmbedding(
                            endpoint=str(config.ai_embedding_external_endpoint),
                            api_key=config.ai_embedding_external_api_key.get_secret_value(),
                            model=config.ai_embedding_external_model,
                            provider=config.ai_embedding_external_provider,
                            dimensions=config.ai_embedding_external_dimensions,
                            counter=TiktokenCounter(config.ai_embedding_tokenizer_encoding),
                            max_request_tokens=config.ai_embedding_external_max_request_tokens,
                            price_per_million=config.ai_embedding_external_price_per_million,
                            budget=self.external_budget,
                            openrouter_provider=config.ai_embedding_external_openrouter_provider,
                        )
                    except (ImportError, OSError, ValueError, RuntimeError, AttributeError):
                        raise AppError(503) from None
                    self._encoder_last_used = time.monotonic()
                    return self._encoder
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
        idle_adapters = []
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
                    idle_adapters.append(self._encoder)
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
                    idle_adapters.append(self._reranker)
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
        for adapter in idle_adapters:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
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

    def try_encoder(self) -> OnnxBgeM3 | ExternalEmbedding | None:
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
            adapters = (self._encoder, self._reranker, self._external_ocr)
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
            with self._quiz_facts_lock:
                self._quiz_facts.clear()
                self._quiz_fact_versions.clear()
            for adapter in adapters:
                close = getattr(adapter, "close", None)
                if callable(close):
                    close()
            trim_process_memory()
