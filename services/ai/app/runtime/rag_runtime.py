from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock
from typing import Any, Literal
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

    def __init__(self, settings: Settings):
        self.settings = settings
        self.scheduler = SlotScheduler(settings.effective_llm_slots)
        self.executor = RagExecutor(settings.ai_rag_workers, settings.ai_rag_admission_seconds)
        self.cancellations = CancelRegistry()
        self._pipeline: GroundedTaskPipeline | None = None
        self._pipeline_lock = Lock()
        self._encoder: OnnxBgeM3 | None = None
        self._encoder_lock = Lock()
        self._reranker: OnnxCrossEncoder | None = None
        self._reranker_lock = Lock()
        self._retrievers: OrderedDict[UUID, TextRetriever] = OrderedDict()
        self._retriever_lock = Lock()
        self._query_vectors: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._query_vector_lock = Lock()
        self._canonical_records: OrderedDict[UUID, list[dict]] = OrderedDict()
        self._canonical_lock = Lock()
        self._quiz_facts: dict[str, list[dict]] = {}
        self._quiz_fact_versions: dict[str, UUID] = {}
        self._quiz_facts_lock = Lock()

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
                            context_tokens=api_context_tokens,
                            max_new_tokens=min(settings.llama_output_ceiling, 1024),
                            output_ceiling=settings.llama_output_ceiling,
                            timeout=settings.llama_timeout_seconds,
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

    def retriever(self, generation_id: UUID, path: Path, *, encoder) -> TextRetriever:
        """Load published corpora; callers must prefilter retrieval with current grants."""
        reranker = self.reranker()
        with self._retriever_lock:
            loaded = self._retrievers.get(generation_id)
            if loaded is None:
                loaded, _, _ = load_retriever(path, encoder=encoder, reranker=reranker)
                self._retrievers[generation_id] = loaded
            self._retrievers.move_to_end(generation_id)
            while len(self._retrievers) > self.MAX_CACHED_RETRIEVERS:
                self._retrievers.popitem(last=False)
            return loaded

    def has_embedding_config(self) -> bool:
        config = self.settings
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

    def get_query_vectors(
        self, profile: str, queries: Iterable[str]
    ) -> dict[tuple[str, str], Any]:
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

    async def probe_llama(self, client: httpx.AsyncClient) -> Literal["connected", "disabled"]:
        if self.settings.llama_mode == "disabled":
            return "disabled"
        if self.settings.llama_mode == "openai_compatible":
            if (
                self.settings.llm_api_base is not None
                and self.settings.llm_api_key is not None
                and self.settings.llm_api_key.get_secret_value().strip()
            ):
                return "connected"
            raise AppError(503)
        try:
            response = await client.get(f"{str(self.settings.llama_url).rstrip('/')}/health")
            if response.status_code == 200 and response.json() == {"status": "ok"}:
                return "connected"
        except (httpx.HTTPError, ValueError):
            pass
        raise AppError(503)

    async def close(self) -> None:
        self.cancellations.cancel_all()
        if self._pipeline is not None and hasattr(self._pipeline.generator, "close"):
            self._pipeline.generator.close()
        await self.executor.close()
