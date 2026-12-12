import asyncio
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event, Lock
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

import httpx
from rag.embedding.bge_embedding import OnnxBgeM3
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.rag_generation import LlamaGenerator
from rag.generation.runtime.scheduler import SlotScheduler
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import TextRetriever
from rag.search.text_reranking import OnnxCrossEncoder

from app.common.errors import AppError
from app.config import Settings
from app.runtime.executor import RagExecutor
from app.runtime.index_storage import AIIndexStorage, IndexStorageError
from app.runtime.openrouter_budget import OpenRouterBudget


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

    def __init__(self, settings: Settings, *, openrouter_budget: OpenRouterBudget | None = None):
        self.settings = settings
        self.external_ai_budget = openrouter_budget
        self.scheduler = SlotScheduler(settings.effective_llm_slots)
        self.executor = RagExecutor(settings.ai_rag_workers, settings.ai_rag_admission_seconds)
        self.background_executor = RagExecutor(
            settings.ai_background_workers,
            settings.ai_rag_admission_seconds,
            thread_name_prefix="ai-bg",
        )
        self._retrieval_pool = ThreadPoolExecutor(
            max_workers=max(4, settings.ai_rag_workers),
            thread_name_prefix="ai-ret",
        )
        self.cancellations = CancelRegistry()
        self._pipeline: GroundedTaskPipeline | None = None
        self._pipeline_lock = Lock()
        self._encoder: OnnxBgeM3 | None = None
        self._encoder_lock = Lock()
        self._reranker: OnnxCrossEncoder | None = None
        self._reranker_lock = Lock()
        self._external_ocr = None
        self._external_ocr_lock = Lock()
        self._retrievers: OrderedDict[UUID, TextRetriever] = OrderedDict()
        self._retriever_lock = Lock()
        self._retriever_inflight: dict[UUID, Lock] = {}
        self._index_storage: AIIndexStorage | None = None
        self._index_storage_lock = Lock()
        self._query_vectors: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._query_vector_lock = Lock()
        self._canonical_records: OrderedDict[UUID, list[dict]] = OrderedDict()
        self._canonical_lock = Lock()
        self._quiz_facts: dict[str, list[dict]] = {}
        self._quiz_fact_versions: dict[str, UUID] = {}
        self._quiz_facts_lock = Lock()
        self._rebuild_needed: OrderedDict[UUID, tuple[UUID | None, str]] = OrderedDict()
        self._rebuild_lock = Lock()
        # Worker-only index GC state: generation -> first time seen unreferenced.
        self.index_gc_seen: dict[UUID, float] = {}
        self.index_gc_last_run: float | None = None

    @property
    def retrieval_pool(self) -> ThreadPoolExecutor:
        return self._retrieval_pool

    def has_canonical_records(self, document_version_id: UUID) -> bool:
        with self._canonical_lock:
            return document_version_id in self._canonical_records

    def canonical_records(self, document_version_id: UUID) -> list[dict]:
        with self._canonical_lock:
            records = self._canonical_records.get(document_version_id)
            if records is None:
                return []
            self._canonical_records.move_to_end(document_version_id)
            return list(records)

    def store_canonical_records(self, document_version_id: UUID, records: list[dict]) -> None:
        with self._canonical_lock:
            self._canonical_records[document_version_id] = list(records)
            self._canonical_records.move_to_end(document_version_id)
            while len(self._canonical_records) > self.MAX_CACHED_CANONICAL:
                self._canonical_records.popitem(last=False)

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

    def pipeline(self) -> GroundedTaskPipeline:
        settings = self.settings
        if settings.ai_testing_controlled_generator_enabled:
            from app.runtime.testing_generator import ControlledTestingGenerator

            with self._pipeline_lock:
                if self._pipeline is None:
                    generator = ControlledTestingGenerator(
                        latency_ms=settings.ai_testing_generator_latency_ms,
                        fault_mode=settings.ai_testing_generator_fault_mode,
                    )
                    self._pipeline = GroundedTaskPipeline(generator, scheduler=self.scheduler)
                return self._pipeline
        if settings.llama_mode == "disabled":
            raise AppError(503)
        with self._pipeline_lock:
            if self._pipeline is None:
                try:
                    if settings.llama_mode == "openai_compatible":
                        if settings.llm_api_base is None or settings.llm_api_key is None:
                            raise ValueError("LLM_API_BASE and LLM_API_KEY are required")
                        openrouter = settings.llm_api_base.host == "openrouter.ai"
                        if self.external_ai_budget is None:
                            raise ValueError("External AI calls require the persistent spend guard")
                        budget_prices = (
                            {
                                "prompt": float(settings.llm_openrouter_max_prompt_price),
                                "completion": float(settings.llm_openrouter_max_completion_price),
                            }
                            if openrouter
                            else {
                                "prompt": float(
                                    settings.ai_external_max_prompt_price_per_million
                                ),
                                "completion": float(
                                    settings.ai_external_max_completion_price_per_million
                                ),
                            }
                        )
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
                            openrouter_max_price=budget_prices if openrouter else None,
                            external_provider=(
                                None if openrouter else settings.ai_external_provider_name
                            ),
                            external_max_price=budget_prices if not openrouter else None,
                            budget_guard=self.external_ai_budget,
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

    def reranker(self) -> OnnxCrossEncoder | None:
        config = self.settings
        if config.ai_reranker_backend == "external":
            from rag.search.external_reranker import ExternalReranker

            with self._reranker_lock:
                if self._reranker is None:
                    try:
                        self._reranker = ExternalReranker(
                            endpoint=str(config.ai_reranker_external_endpoint),
                            api_key=config.ai_reranker_external_api_key.get_secret_value(),
                            model=config.ai_reranker_external_model,
                            provider=config.ai_reranker_external_provider,
                            openrouter_provider=config.ai_reranker_external_openrouter_provider,
                            max_request_tokens=config.ai_reranker_external_max_request_tokens,
                            max_documents=config.ai_reranker_external_max_documents,
                            price_per_million=config.ai_reranker_external_price_per_million,
                            budget=self.external_ai_budget,
                        )
                    except (OSError, ValueError, TypeError):
                        raise AppError(503) from None
                return self._reranker
        if not all(
            (
                config.ai_reranker_model_path,
                config.ai_reranker_tokenizer_path,
                config.ai_reranker_repo,
                config.ai_reranker_revision,
                config.ai_reranker_variant,
            )
        ):
            return None
        with self._reranker_lock:
            if self._reranker is None:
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
            return self._reranker

    def store_retriever(self, generation_id: UUID, loaded: TextRetriever) -> None:
        evicted = []
        with self._retriever_lock:
            self._retrievers[generation_id] = loaded
            self._retrievers.move_to_end(generation_id)
            while len(self._retrievers) > self.MAX_CACHED_RETRIEVERS:
                evicted.append(self._retrievers.popitem(last=False)[0])
        storage = self._index_storage
        if storage is not None:
            for evicted_generation in evicted:
                storage.evict(evicted_generation)

    def index_storage(self) -> AIIndexStorage:
        if self.settings.ai_index_root is None:
            raise AppError(503)
        with self._index_storage_lock:
            if self._index_storage is None:
                try:
                    self._index_storage = AIIndexStorage(
                        self.settings.ai_index_root,
                        backend=self.settings.ai_index_storage_backend,
                        bucket_name=self.settings.ai_index_gcs_bucket_name,
                        prefix=self.settings.ai_index_gcs_prefix,
                    )
                except IndexStorageError:
                    raise AppError(503) from None
            return self._index_storage

    def published_index_directory(self, generation_id: UUID, artifact_path: str | None):
        try:
            return self.index_storage().resolve_generation(generation_id, artifact_path)
        except IndexStorageError:
            raise AppError(503) from None

    def publish_index_generation(self, generation_id: UUID, local_path: Path) -> str:
        try:
            return self.index_storage().publish_generation(generation_id, local_path)
        except IndexStorageError:
            raise AppError(503) from None

    def cleanup_local_index_build(self, local_path: Path) -> None:
        if self.settings.ai_index_storage_backend == "gcs":
            import shutil

            shutil.rmtree(local_path, ignore_errors=True)

    def retriever(self, generation_id: UUID, path: Path, *, encoder) -> TextRetriever:
        """Load published corpora; callers must prefilter retrieval with current grants."""
        with self._retriever_lock:
            loaded = self._retrievers.get(generation_id)
            if loaded is not None:
                self._retrievers.move_to_end(generation_id)
                return loaded
            load_lock = self._retriever_inflight.get(generation_id)
            if load_lock is None:
                load_lock = Lock()
                self._retriever_inflight[generation_id] = load_lock
        with load_lock:
            with self._retriever_lock:
                loaded = self._retrievers.get(generation_id)
                if loaded is not None:
                    self._retrievers.move_to_end(generation_id)
                    return loaded
            try:
                reranker = self.reranker()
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
            return config.ai_index_root is not None and self.external_ai_budget is not None
        return config.ai_index_root is not None and all(
            (
                config.ai_embedding_model_path,
                config.ai_embedding_tokenizer_path,
                config.ai_embedding_repo,
                config.ai_embedding_revision,
                config.ai_embedding_variant,
            )
        )

    def encoder(self) -> OnnxBgeM3:
        config = self.settings
        with self._encoder_lock:
            if self._encoder is None:
                if config.ai_embedding_backend == "external":
                    from rag.chunking.token_budget import LocalTokenizer, TiktokenCounter
                    from rag.embedding.external_embedding import ExternalEmbedding

                    try:
                        counter = (
                            TiktokenCounter(config.ai_embedding_tokenizer_encoding)
                            if config.ai_embedding_tokenizer_encoding is not None
                            else LocalTokenizer(config.ai_embedding_tokenizer_path)
                        )
                        self._encoder = ExternalEmbedding(
                            endpoint=str(config.ai_embedding_external_endpoint),
                            api_key=config.ai_embedding_external_api_key.get_secret_value(),
                            model=config.ai_embedding_external_model,
                            provider=config.ai_embedding_external_provider,
                            openrouter_provider=config.ai_embedding_external_openrouter_provider,
                            dimensions=config.ai_embedding_external_dimensions,
                            counter=counter,
                            max_request_tokens=config.ai_embedding_external_max_request_tokens,
                            price_per_million=config.ai_embedding_external_price_per_million,
                            budget=self.external_ai_budget,
                        )
                    except (ImportError, OSError, ValueError, TypeError):
                        raise AppError(503) from None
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
            return self._encoder

    def evict_retriever(self, generation_id: UUID) -> None:
        with self._retriever_lock:
            self._retrievers.pop(generation_id, None)
        if self._index_storage is not None:
            self._index_storage.evict(generation_id)

    def try_encoder(self) -> OnnxBgeM3 | None:
        try:
            return self.encoder()
        except AppError as exc:
            if exc.status_code == 503:
                return None
            raise

    def external_ocr_backend(self):
        if self.settings.ai_ocr_backend != "external":
            return None
        with self._external_ocr_lock:
            if self._external_ocr is None:
                config = self.settings
                if self.external_ai_budget is None:
                    raise AppError(503)
                try:
                    common = {
                        "endpoint": str(config.ai_ocr_external_endpoint),
                        "model": config.ai_ocr_external_model,
                        "provider": config.ai_ocr_external_provider,
                        "languages": tuple(config.ai_ocr_external_languages),
                        "openrouter_provider": config.ai_ocr_external_openrouter_provider,
                        "max_image_bytes": config.ai_ocr_external_max_image_bytes,
                        "budget": self.external_ai_budget,
                    }
                    from rag.idp.backends.openrouter_mistral_ocr import OpenRouterMistralOCRBackend

                    if config.ai_ocr_external_api_key is None:
                        raise ValueError("OpenRouter OCR key is unavailable")
                    self._external_ocr = OpenRouterMistralOCRBackend(
                        **common,
                        api_key=config.ai_ocr_external_api_key.get_secret_value(),
                    )
                except (ImportError, OSError, TypeError, ValueError):
                    raise AppError(503) from None
            return self._external_ocr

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
            for query in queries:
                key = (profile, query)
                vec = self._query_vectors.get(key)
                if vec is not None:
                    self._query_vectors.move_to_end(key)
                    out[key] = vec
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

    async def probe_llama(
        self, client: httpx.AsyncClient
    ) -> Literal["connected", "configured", "disabled"]:
        if self.settings.llama_mode == "disabled":
            return "disabled"
        try:
            if self.settings.llama_mode == "openai_compatible":
                base, key = self.settings.llm_api_base, self.settings.llm_api_key
                if base is None or key is None or not key.get_secret_value().strip():
                    raise AppError(503)
                base_url = str(base).rstrip("/").removesuffix("/chat/completions")
                if base.host == "openrouter.ai":
                    model_path = quote(self.settings.llm_model, safe="/")
                    response = await client.get(
                        f"{base_url}/models/{model_path}/endpoints",
                        headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                        follow_redirects=False,
                    )
                    if response.status_code != 200:
                        raise AppError(503)
                    payload = response.json()
                    endpoints = payload.get("data", {}).get("endpoints") if isinstance(payload, dict) else None
                    if not isinstance(endpoints, list):
                        raise AppError(503)
                    for endpoint in endpoints:
                        if not isinstance(endpoint, dict) or endpoint.get("tag") != self.settings.llm_openrouter_provider:
                            continue
                        supported = endpoint.get("supported_parameters")
                        pricing = endpoint.get("pricing")
                        if not isinstance(supported, list) or not isinstance(pricing, dict):
                            continue
                        try:
                            prompt_price = Decimal(str(pricing["prompt"])) * Decimal(1_000_000)
                            completion_price = Decimal(str(pricing["completion"])) * Decimal(1_000_000)
                        except (KeyError, TypeError, InvalidOperation):
                            continue
                        max_prompt = endpoint.get("max_prompt_tokens")
                        max_completion = endpoint.get("max_completion_tokens")
                        if (
                            "structured_outputs" in supported
                            and prompt_price <= self.settings.llm_openrouter_max_prompt_price
                            and completion_price <= self.settings.llm_openrouter_max_completion_price
                            and type(max_prompt) is int
                            and max_prompt >= (self.settings.llm_context_tokens or 16_384)
                            and type(max_completion) is int
                            and max_completion >= self.settings.llama_output_ceiling
                        ):
                            return "connected"
                    raise AppError(503)
                response = await client.get(
                    f"{base_url}/models",
                    headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                    follow_redirects=False,
                )
                if response.status_code in {404, 405}:
                    return "configured"
                if response.status_code == 200:
                    payload = response.json()
                    if (
                        isinstance(payload, dict)
                        and isinstance(payload.get("data"), list)
                        and any(
                            isinstance(model, dict) and model.get("id") == self.settings.llm_model
                            for model in payload["data"]
                        )
                    ):
                        return "connected"
                raise AppError(503)
            response = await client.get(f"{str(self.settings.llama_url).rstrip('/')}/health")
            if response.status_code == 200 and response.json() == {"status": "ok"}:
                return "connected"
        except (httpx.HTTPError, ValueError):
            pass
        raise AppError(503)

    async def close(self) -> None:
        self.cancellations.cancel_all()
        try:
            await asyncio.gather(
                self.executor.close(),
                self.background_executor.close(),
                asyncio.to_thread(self._retrieval_pool.shutdown, wait=True, cancel_futures=True),
            )
        finally:
            if self._pipeline is not None and hasattr(self._pipeline.generator, "close"):
                self._pipeline.generator.close()
            if self._external_ocr is not None:
                self._external_ocr.close()
            if self._index_storage is not None:
                self._index_storage.clear_cache()
            if self.settings.ai_embedding_backend == "external" and self._encoder is not None:
                self._encoder.client.close()
            if self.settings.ai_reranker_backend == "external" and self._reranker is not None:
                self._reranker.client.close()
