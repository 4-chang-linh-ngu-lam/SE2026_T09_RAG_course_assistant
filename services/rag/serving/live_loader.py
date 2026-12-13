"""Live published-corpus loader and production OnlineRagService composition."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..generation.llm_client import (
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    OpenAICompatGenerator,
)
from ..indexing.artifact_store import ArtifactReference, S3CorpusStore
from ..indexing.embedding_store import load_generation, profile_id, save_generation
from ..indexing.rag_corpus import input_counter, load_index_bundle
from ..ingestion.cli import DeterministicTestEncoder
from ..pipeline import RagPipeline, educational_structured_config
from ..retrieval.conversation_compaction import ConversationCompactor
from ..retrieval.retrieval import TextRetriever
from ..worker.secret_loader import runtime_secret
from .cache_quota import (
    AnswerCache,
    InMemoryQuotaLimiter,
    InMemoryTTLAnswerCache,
    QuotaExceededError,
    QuotaLimiter,
    RedisAnswerCache,
    RedisQuotaLimiter,
    build_answer_cache_key,
)
from .core_access import CoreAccessClient, build_core_access_client
from .resilience import ResilientGenerator
from .service import OnlineRagService, QueryRequestPayload
from .state_store import (
    ConversationStateStore,
    InMemoryTTLStateStore,
    RedisConversationStateStore,
)

LOGGER = logging.getLogger("services.rag.serving.live")


def resolve_runtime_encoder(encoder=None):
    """Resolve embedding encoder with fail-closed production guard.

    Supports ``OnnxBgeM3`` when ``RAG_BGE_MODEL_PATH`` and
    ``RAG_BGE_TOKENIZER_PATH`` are configured. ``DeterministicTestEncoder`` is
    strictly forbidden whenever ``RAG_ENV != 'local'``.
    """
    is_local = os.environ.get("RAG_ENV", "local") == "local"
    if encoder is not None:
        if not is_local and isinstance(encoder, DeterministicTestEncoder):
            raise RuntimeError(
                "DeterministicTestEncoder is forbidden when RAG_ENV != 'local'"
            )
        return encoder

    embedding_url = os.environ.get("RAG_EMBEDDING_API_URL", "").strip()
    if embedding_url:
        from ..embedding.http_embedding import (
            DEFAULT_EMBEDDING_MODEL,
            HttpEmbeddingEncoder,
        )

        return HttpEmbeddingEncoder(
            endpoint_url=embedding_url,
            model=os.environ.get("RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
            api_key=(
                runtime_secret("RAG_EMBEDDING_API_KEY")
                or runtime_secret("NVIDIA_API_KEY")
            ),
            dimension=int(os.environ.get("RAG_EMBEDDING_DIMENSION", "1024")),
            max_tokens=int(os.environ.get("RAG_EMBEDDING_MAX_TOKENS", "512")),
            timeout_s=float(os.environ.get("RAG_EMBEDDING_TIMEOUT_SECONDS", "30")),
        )

    model_path = os.environ.get("RAG_BGE_MODEL_PATH", "").strip()
    tokenizer_path = os.environ.get("RAG_BGE_TOKENIZER_PATH", "").strip()
    if model_path or tokenizer_path:
        if not (model_path and tokenizer_path):
            raise RuntimeError(
                "Both RAG_BGE_MODEL_PATH and RAG_BGE_TOKENIZER_PATH must be set together"
            )
        from ..embedding.bge_embedding import OnnxBgeM3

        provenance = {
            "repo": os.environ.get("RAG_BGE_PROVENANCE_REPO", "BAAI/bge-m3"),
            "revision": os.environ.get("RAG_BGE_PROVENANCE_REVISION", "local-mounted"),
            "variant": os.environ.get("RAG_BGE_PROVENANCE_VARIANT", "onnx-int8"),
        }
        threads = int(os.environ.get("RAG_BGE_THREADS", "2"))
        return OnnxBgeM3(
            model_path,
            tokenizer_path,
            provenance=provenance,
            threads=threads,
        )

    if not is_local:
        raise RuntimeError(
            "Real embedding encoder (RAG_BGE_MODEL_PATH + RAG_BGE_TOKENIZER_PATH) "
            "is required when RAG_ENV != 'local'; DeterministicTestEncoder is forbidden in production"
        )
    return DeterministicTestEncoder()


def build_state_store() -> tuple[ConversationStateStore, str]:
    """Create Redis-backed conversation state store when RAG_REDIS_URL is set."""
    redis_url = runtime_secret("RAG_REDIS_URL")
    ttl_seconds = int(os.environ.get("RAG_CONVERSATION_TTL_SECONDS", "1800"))
    if redis_url:
        import redis

        client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=float(os.environ.get("RAG_REDIS_CONNECT_TIMEOUT", "2.0")),
            socket_timeout=float(os.environ.get("RAG_REDIS_TIMEOUT", "2.0")),
            decode_responses=False,
        )
        return (
            RedisConversationStateStore(
                client,
                ttl_seconds=ttl_seconds,
                key_prefix=os.environ.get("RAG_REDIS_KEY_PREFIX", "lumi:rag:conv"),
            ),
            "redis",
        )
    if os.environ.get("RAG_ENV", "local") != "local":
        LOGGER.warning(
            "RAG_REDIS_URL is not configured in non-local mode; falling back to in-memory TTL state store"
        )
    return InMemoryTTLStateStore(ttl_seconds=ttl_seconds), "memory"


def build_resilient_generator(
    *,
    generator=None,
    fallback_generator=None,
) -> ResilientGenerator | None:
    """Wrap NIM (or injected) generator with concurrency semaphore & circuit breaker."""
    primary = generator
    if primary is None:
        api_key = runtime_secret("LLM_API_KEY") or runtime_secret("NVIDIA_API_KEY")
        if not api_key:
            return None
        primary = OpenAICompatGenerator(
            api_key=api_key,
            base_url=os.environ.get("LLM_BASE_URL", DEFAULT_LLM_BASE_URL),
            model=os.environ.get(
                "LLM_MODEL",
                os.environ.get("RAG_NIM_MODEL", DEFAULT_LLM_MODEL),
            ),
            enable_thinking=os.environ.get("RAG_ENABLE_THINKING", "false").lower()
            in {"1", "true", "yes"},
            max_tokens=int(os.environ.get("RAG_LLM_MAX_TOKENS", "2048")),
            max_retries=int(os.environ.get("RAG_LLM_MAX_RETRIES", "3")),
            timeout_s=float(
                os.environ.get(
                    "LLM_TIMEOUT_SECONDS",
                    os.environ.get("RAG_NIM_TIMEOUT_SECONDS", "45.0"),
                )
            ),
        )
    secondary = fallback_generator
    if secondary is None:
        fb_key = runtime_secret("LLM_FALLBACK_API_KEY")
        fb_url = os.environ.get("LLM_FALLBACK_BASE_URL", "").strip()
        fb_model = os.environ.get("LLM_FALLBACK_MODEL", "").strip()
        if fb_key and fb_url and fb_model:
            secondary = OpenAICompatGenerator(
                api_key=fb_key,
                base_url=fb_url,
                model=fb_model,
                timeout_s=float(os.environ.get("LLM_TIMEOUT_SECONDS", "45.0")),
            )
    return ResilientGenerator(
        primary,
        fallback=secondary,
        max_concurrency=int(os.environ.get("RAG_LLM_MAX_CONCURRENCY", "16")),
        acquire_timeout_seconds=float(os.environ.get("RAG_LLM_ACQUIRE_TIMEOUT", "5.0")),
        failure_threshold=int(os.environ.get("RAG_CB_FAILURE_THRESHOLD", "5")),
        recovery_timeout_seconds=float(os.environ.get("RAG_CB_RECOVERY_SECONDS", "30.0")),
        degrade_vision_to_text=True,
    )


def build_reranker():
    """Build an optional Cross-Encoder Reranker from environment variables.

    Supports either local ONNX (``RAG_RERANKER_ONNX_MODEL`` + ``RAG_RERANKER_TOKENIZER``)
    or an HTTP reranking endpoint (``RAG_RERANKER_URL``, e.g. NIM bge-reranker-v2-m3,
    Jina, Cohere, or a local TEI container). Returns ``None`` when disabled or unconfigured.
    """
    enabled = os.environ.get("RAG_ENABLE_RERANKER", "auto").strip().lower()
    if enabled in {"0", "false", "no"}:
        return None
    onnx_model = os.environ.get("RAG_RERANKER_ONNX_MODEL", "").strip()
    onnx_tok = os.environ.get("RAG_RERANKER_TOKENIZER", "").strip()
    if onnx_model and onnx_tok:
        from ..retrieval.reranker import OnnxCrossEncoderReranker

        return OnnxCrossEncoderReranker(
            model_path=onnx_model,
            tokenizer_path=onnx_tok,
            max_length=int(os.environ.get("RAG_RERANKER_MAX_LENGTH", "512")),
            max_pairs=int(os.environ.get("RAG_RERANKER_MAX_PAIRS", "64")),
        )
    url = os.environ.get("RAG_RERANKER_URL", "").strip()
    if not url and enabled in {"1", "true", "yes"}:
        from ..retrieval.reranker import DEFAULT_NIM_RERANK_URL

        url = DEFAULT_NIM_RERANK_URL
    if not url:
        return None
    from ..retrieval.reranker import DEFAULT_RERANK_MODEL, HttpCrossEncoderReranker

    return HttpCrossEncoderReranker(
        url=url,
        model=os.environ.get("RAG_RERANKER_MODEL", DEFAULT_RERANK_MODEL).strip() or DEFAULT_RERANK_MODEL,
        api_key=runtime_secret("RAG_RERANKER_API_KEY") or runtime_secret("LLM_API_KEY") or runtime_secret("NVIDIA_API_KEY"),
        api_format=os.environ.get("RAG_RERANKER_FORMAT", "nim").strip().lower() or "nim",
        timeout_s=float(os.environ.get("RAG_RERANKER_TIMEOUT_SECONDS", "8.0")),
        max_pairs=int(os.environ.get("RAG_RERANKER_MAX_PAIRS", "64")),
    )


@dataclass(frozen=True)
class _CorpusSnapshot:
    fingerprint: str
    pipeline: RagPipeline | None
    document_to_child_ids: dict[str, set[str]]
    source_to_child_ids: dict[str, set[str]]
    published_documents: int
    loaded_at: float
    dense_backend_type: str = "in_memory"


class PublishedCorpusCache:
    """Thread-safe cache that merges all active published S3 corpus bundles."""

    def __init__(
        self,
        *,
        documents,
        indexing,
        ai_storage,
        encoder,
        generator,
        work_root: str | Path,
        qdrant_index=None,
        reranker=None,
        refresh_interval_seconds: float = 5.0,
        enable_math_tool: bool = True,
        enable_visual_evidence: bool = False,
        enable_premise_verifier: bool = False,
        enable_multihop_planner: bool = True,
        planner_always_plan: bool = False,
        enable_conversation_rewriter: bool = True,
        selective_thinking: bool = False,
        thinking_max_tokens: int = 4096,
    ):
        self.documents = documents
        self.indexing = indexing
        self.corpus_store = S3CorpusStore(ai_storage)
        self.encoder = encoder
        self.generator = generator
        self.qdrant_index = qdrant_index
        self.reranker = reranker
        self.cache_root = Path(work_root) / "serving_cache"
        self.refresh_interval_seconds = max(0.0, float(refresh_interval_seconds))
        self.enable_math_tool = enable_math_tool
        self.enable_visual_evidence = enable_visual_evidence
        self.enable_premise_verifier = enable_premise_verifier
        self.enable_multihop_planner = enable_multihop_planner
        self.planner_always_plan = planner_always_plan
        self.enable_conversation_rewriter = enable_conversation_rewriter
        self.selective_thinking = selective_thinking
        self.thinking_max_tokens = thinking_max_tokens
        self._lock = threading.RLock()
        self._snapshot: _CorpusSnapshot | None = None
        self._last_checked: float = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._last_checked = 0.0
            self._snapshot = None

    def _discover_published_artifacts(
        self,
    ) -> list[tuple[str, str, str | None, ArtifactReference]]:
        published_versions = self.documents.list_published_versions()
        items: list[tuple[str, str, str | None, ArtifactReference]] = []
        for version in published_versions:
            run_id = version.get("indexing_run_id")
            if not run_id:
                continue
            run = self.indexing.get_run(run_id)
            if not run or run.get("status") != "VERIFIED":
                continue
            manifest_key = run.get("artifact_manifest_key")
            manifest_sha = run.get("artifact_manifest_sha256")
            if not manifest_key or not manifest_sha:
                continue
            prefix = manifest_key.rsplit("/", 1)[0]
            ref = ArtifactReference(
                prefix=prefix,
                manifest_key=manifest_key,
                manifest_sha256=manifest_sha,
            )
            gen_id = (
                str(run["generation_id"])
                if run.get("generation_id") is not None
                else None
            )
            items.append((str(version["document_id"]), str(version["id"]), gen_id, ref))
        items.sort(key=lambda item: (item[0], item[1], item[3].manifest_sha256))
        return items

    def _ensure_local_bundle(self, ref: ArtifactReference) -> dict:
        bundle_dir = self.cache_root / "bundles" / ref.manifest_sha256[:24]
        manifest_path = bundle_dir / "manifest.json"
        if manifest_path.exists():
            try:
                return load_index_bundle(bundle_dir)
            except Exception as exc:
                LOGGER.warning(
                    "Cached index bundle unreadable (%s); re-downloading from object store",
                    type(exc).__name__,
                )
        if bundle_dir.exists():
            import shutil

            shutil.rmtree(bundle_dir, ignore_errors=True)
        return self.corpus_store.download(ref, bundle_dir)

    def _build_snapshot(
        self,
        items: list[tuple[str, str, str | None, ArtifactReference]],
        fingerprint: str,
    ) -> _CorpusSnapshot:
        if not items:
            return _CorpusSnapshot(
                fingerprint=fingerprint,
                pipeline=None,
                document_to_child_ids={},
                source_to_child_ids={},
                published_documents=0,
                loaded_at=time.monotonic(),
            )

        all_bundles: list[dict] = []
        all_sources: dict[str, str] = {}
        all_rows: list[dict] = []
        all_vectors: list[np.ndarray] = []
        profile: dict | None = None
        doc_to_children: dict[str, set[str]] = {}
        source_to_children: dict[str, set[str]] = {}
        canonical_assets: dict[str, dict] = {}
        version_to_generation: dict[str, str] = {}

        for document_id, version_id, generation_id, ref in items:
            loaded = self._ensure_local_bundle(ref)
            gen_rows, gen_vectors, gen_profile, _gen_manifest = load_generation(
                loaded["generation_dir"]
            )
            if profile is None:
                profile = gen_profile
            elif gen_profile.get("dimension") != profile.get("dimension"):
                LOGGER.warning(
                    "Skipping document %s with mismatched embedding dimension", document_id
                )
                continue

            doc_children = doc_to_children.setdefault(document_id, set())
            for bundle in loaded["bundles"]:
                sid = bundle["source_id"]
                all_bundles.append(bundle)
                if generation_id:
                    version_to_generation[sid] = generation_id
                    version_to_generation[version_id] = generation_id
                src_children = source_to_children.setdefault(sid, set())
                for child in bundle.get("children", ()):
                    cid = child["id"]
                    doc_children.add(cid)
                    src_children.add(cid)
            all_sources.update(loaded["sources"])
            all_rows.extend(gen_rows)
            all_vectors.append(gen_vectors)
            for asset in loaded.get("manifest", {}).get("canonical_assets", ()):
                if isinstance(asset, dict) and asset.get("asset_id"):
                    canonical_assets[asset["asset_id"]] = asset

        if not all_vectors or profile is None:
            return _CorpusSnapshot(
                fingerprint=fingerprint,
                pipeline=None,
                document_to_child_ids=doc_to_children,
                source_to_child_ids=source_to_children,
                published_documents=0,
                loaded_at=time.monotonic(),
            )

        merged_vectors = np.concatenate(all_vectors, axis=0)
        merged_dir = self.cache_root / "merged" / fingerprint[:24]
        if not (merged_dir / "manifest.json").exists():
            if merged_dir.exists():
                import shutil

                shutil.rmtree(merged_dir, ignore_errors=True)
            save_generation(merged_dir, all_rows, merged_vectors, profile)

        dense_backend = None
        dense_backend_type = "in_memory"
        if (
            self.qdrant_index is not None
            and version_to_generation
            and len(version_to_generation) >= len(all_bundles)
        ):
            dense_backend = self.qdrant_index.multi_backend(
                version_to_generation=version_to_generation,
                encoder_profile_id=profile_id(profile),
            )
            dense_backend_type = "qdrant"

        retriever = TextRetriever(
            all_bundles,
            sources=all_sources,
            generation_dir=merged_dir,
            encoder=self.encoder,
            chunk_counter=input_counter(self.encoder),
            context_counter=getattr(self.generator, "counter", None),
            config=educational_structured_config(),
            reranker=self.reranker,
            dense_backend=dense_backend,
        )
        verifier = None
        if self.enable_premise_verifier:
            from ..citations.answerability import PremiseAwareAnswerabilityVerifier

            verifier = PremiseAwareAnswerabilityVerifier(self.generator)
        planner = None
        if self.enable_multihop_planner:
            from ..retrieval.multihop import GeneratorMultiHopPlanner

            planner = GeneratorMultiHopPlanner(
                self.generator, always_plan=self.planner_always_plan
            )
        conv_rewriter = None
        if self.enable_conversation_rewriter:
            from ..retrieval.conversation_state import ModelConversationQueryRewriter

            conv_rewriter = ModelConversationQueryRewriter(self.generator)
        pipeline = RagPipeline(
            retriever,
            generator=self.generator,
            answer_policy="edu_tutor",
            verifier=verifier,
            multihop_planner=planner,
            conversation_query_rewriter=conv_rewriter,
            enable_math_tool=self.enable_math_tool,
            enable_visual_evidence=self.enable_visual_evidence,
            selective_thinking=self.selective_thinking,
            thinking_max_tokens=self.thinking_max_tokens,
            enable_map_reduce_synthesis=os.environ.get(
                "RAG_ENABLE_MAP_REDUCE_SYNTHESIS", "true"
            ).lower()
            not in {"0", "false", "no"},
        )
        return _CorpusSnapshot(
            fingerprint=fingerprint,
            pipeline=pipeline,
            document_to_child_ids=doc_to_children,
            source_to_child_ids=source_to_children,
            published_documents=len(items),
            loaded_at=time.monotonic(),
            dense_backend_type=dense_backend_type,
        )

    def current(self, *, force_refresh: bool = False) -> _CorpusSnapshot:
        with self._lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._snapshot is not None
                and (now - self._last_checked) < self.refresh_interval_seconds
            ):
                return self._snapshot
            items = self._discover_published_artifacts()
            fp_payload = json.dumps(
                [(d, v, g, r.manifest_sha256) for d, v, g, r in items],
                separators=(",", ":"),
            ).encode("utf-8")
            fingerprint = hashlib.sha256(fp_payload).hexdigest()
            self._last_checked = now
            if self._snapshot is not None and self._snapshot.fingerprint == fingerprint:
                return self._snapshot
            self._snapshot = self._build_snapshot(items, fingerprint)
            return self._snapshot


class LiveOnlineRagService:
    """OnlineRagService facade backed by live published S3 corpora and Redis state."""

    def __init__(
        self,
        corpus_cache: PublishedCorpusCache,
        *,
        state_store: ConversationStateStore,
        state_store_backend: str,
        allow_all_published_local: bool = False,
        core_access_client: CoreAccessClient | None = None,
        answer_cache: AnswerCache | None = None,
        quota_limiter: QuotaLimiter | None = None,
        compactor: ConversationCompactor | None = None,
    ):
        from collections import deque

        self.corpus_cache = corpus_cache
        self.state_store = state_store
        self.state_store_backend = state_store_backend
        self.allow_all_published_local = allow_all_published_local
        self.core_access_client = core_access_client
        self.answer_cache = answer_cache
        self.quota_limiter = quota_limiter
        if compactor is not None:
            self.compactor: ConversationCompactor | None = compactor
        elif os.environ.get("RAG_ENABLE_MEMORY_COMPACTION", "true").lower() not in {
            "0",
            "false",
            "no",
        }:
            self.compactor = ConversationCompactor(
                generator=getattr(corpus_cache, "generator", None),
                compact_every=max(1, int(os.environ.get("RAG_MEMORY_COMPACT_EVERY", "3"))),
            )
        else:
            self.compactor = None
        self._lock = threading.Lock()
        self._latencies_ms: deque[float] = deque(maxlen=500)
        self._counts = {
            "total_requests": 0,
            "answered": 0,
            "misconception_corrected": 0,
            "needs_clarification": 0,
            "insufficient_evidence": 0,
            "generation_failed": 0,
            "overloaded_429": 0,
            "quota_exceeded_429": 0,
            "circuit_open_503": 0,
            "auth_denied_403": 0,
            "cache_hits": 0,
            "cache_misses": 0,
        }

    def _build_authorizer(self, snapshot: _CorpusSnapshot, req: QueryRequestPayload):
        is_local = os.environ.get("RAG_ENV", "local") == "local"

        def _authorize(
            tenant_id: str,
            user_id: str,
            class_id: str,
            scope_source_ids: tuple[str, ...],
        ) -> set[str]:
            if self.core_access_client is not None:
                self.core_access_client.verify_ai_tutor_access(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    class_id=class_id,
                )
            if req.authorized_document_ids is None:
                if is_local and self.allow_all_published_local:
                    allowed: set[str] = set()
                    for children in snapshot.document_to_child_ids.values():
                        allowed.update(children)
                else:
                    raise PermissionError(
                        "authorized_document_ids must be provided by trusted core service"
                    )
            else:
                allowed = set()
                for doc_id in req.authorized_document_ids:
                    allowed.update(snapshot.document_to_child_ids.get(str(doc_id), ()))
                    allowed.update(snapshot.source_to_child_ids.get(str(doc_id), ()))

            if scope_source_ids:
                scoped: set[str] = set()
                for sid in scope_source_ids:
                    scoped.update(snapshot.source_to_child_ids.get(str(sid), ()))
                    scoped.update(snapshot.document_to_child_ids.get(str(sid), ()))
                allowed &= scoped

            if not allowed:
                raise PermissionError(
                    "no authorized published documents available for this request"
                )
            return allowed

        return _authorize

    def _service_for_request(self, req: QueryRequestPayload) -> OnlineRagService:
        snapshot = self.corpus_cache.current()
        if snapshot.pipeline is None:
            raise ValueError("no published documents are currently indexed")
        return OnlineRagService(
            snapshot.pipeline,
            authorizer=self._build_authorizer(snapshot, req),
            state_store=self.state_store,
        )

    def query(self, req: QueryRequestPayload) -> dict:
        from .resilience import CircuitOpenError, GeneratorOverloadedError

        started = time.perf_counter()
        with self._lock:
            self._counts["total_requests"] += 1

        snapshot = self.corpus_cache.current()
        if snapshot.pipeline is None:
            raise ValueError("no published documents are currently indexed")

        authorizer = self._build_authorizer(snapshot, req)
        try:
            # Always verify fail-closed authorization before quota or cache lookup.
            authorizer(req.tenant_id, req.user_id, req.class_id, req.scope_source_ids)
        except PermissionError:
            with self._lock:
                self._counts["auth_denied_403"] += 1
            raise

        if self.quota_limiter is not None:
            try:
                self.quota_limiter.check_and_consume(req.tenant_id, req.user_id)
            except QuotaExceededError:
                with self._lock:
                    self._counts["quota_exceeded_429"] += 1
                raise

        is_standalone = req.conversation_id is None
        if not is_standalone and req.conversation_id:
            try:
                loaded_state = self.state_store.load(
                    req.tenant_id, req.user_id, req.conversation_id
                )
                is_standalone = loaded_state.turn_count == 0
            except Exception as exc:
                LOGGER.warning(
                    "Failed to load conversation state for cache check (%s); bypassing answer cache",
                    type(exc).__name__,
                )
                is_standalone = False

        cache_key = None
        if self.answer_cache is not None and is_standalone:
            cache_key = build_answer_cache_key(
                tenant_id=req.tenant_id,
                class_id=req.class_id,
                corpus_fingerprint=snapshot.fingerprint,
                authorized_document_ids=req.authorized_document_ids,
                scope_source_ids=req.scope_source_ids,
                query=req.query,
            )
            cached = self.answer_cache.get(cache_key)
            if cached is not None:
                latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                result = {**cached, "cache_hit": True, "latency_ms": latency_ms}
                with self._lock:
                    self._counts["cache_hits"] += 1
                    self._latencies_ms.append(latency_ms)
                    status = result.get("status", "answered")
                    if status in self._counts:
                        self._counts[status] += 1
                return result
            with self._lock:
                self._counts["cache_misses"] += 1

        try:
            svc = OnlineRagService(
                snapshot.pipeline,
                authorizer=authorizer,
                state_store=self.state_store,
                compactor=self.compactor,
            )
            res = svc.query(req)
        except GeneratorOverloadedError:
            with self._lock:
                self._counts["overloaded_429"] += 1
            raise
        except CircuitOpenError:
            with self._lock:
                self._counts["circuit_open_503"] += 1
            raise
        except PermissionError:
            with self._lock:
                self._counts["auth_denied_403"] += 1
            raise

        res["cache_hit"] = False
        status = res.get("status", "generation_failed")
        if (
            cache_key is not None
            and self.answer_cache is not None
            and status in {"answered", "misconception_corrected"}
        ):
            try:
                self.answer_cache.set(cache_key, res)
            except Exception:
                LOGGER.warning("Failed to populate answer cache", exc_info=False)

        with self._lock:
            self._latencies_ms.append(float(res.get("latency_ms", 0.0)))
            if status in self._counts:
                self._counts[status] += 1
        return res

    def stream_query(self, req: QueryRequestPayload):
        try:
            res = self.query(req)
        except QuotaExceededError as exc:
            def _quota_err():
                yield f"event: error\ndata: {json.dumps({'code': 429, 'detail': str(exc), 'retry_after': exc.retry_after_seconds}, ensure_ascii=False)}\n\n"
            return _quota_err()
        except PermissionError as exc:
            def _perm_err():
                yield f"event: error\ndata: {json.dumps({'code': 403, 'detail': str(exc)}, ensure_ascii=False)}\n\n"
            return _perm_err()
        except ValueError as exc:
            def _val_err():
                yield f"event: error\ndata: {json.dumps({'code': 400, 'detail': str(exc)}, ensure_ascii=False)}\n\n"
            return _val_err()
        except Exception as exc:
            LOGGER.warning("SSE query stream failed", exc_info=True)
            err_code = type(exc).__name__

            def _gen_err():
                yield f"event: error\ndata: {json.dumps({'code': 503, 'detail': err_code}, ensure_ascii=False)}\n\n"
            return _gen_err()

        def _emit():
            yield f"event: status\ndata: {json.dumps({'stage': 'cached' if res.get('cache_hit') else 'answered'}, ensure_ascii=False)}\n\n"
            if res.get("correction_note"):
                yield f"event: correction\ndata: {json.dumps({'correction_note': res['correction_note']}, ensure_ascii=False)}\n\n"
            for idx, claim in enumerate(res.get("claims", ()), 1):
                yield f"event: claim\ndata: {json.dumps({'index': idx, 'text': claim.get('text', ''), 'evidence': claim.get('evidence', [])}, ensure_ascii=False)}\n\n"
            if res.get("general_knowledge_note"):
                yield f"event: general_knowledge\ndata: {json.dumps({'general_knowledge_note': res['general_knowledge_note']}, ensure_ascii=False)}\n\n"
            if res.get("returned_assets"):
                yield f"event: media\ndata: {json.dumps({'media_refs': res['media_refs'], 'returned_assets': res['returned_assets']}, ensure_ascii=False)}\n\n"
            yield f"event: done\ndata: {json.dumps({'status': res['status'], 'answer': res['answer'], 'clarification_question': res['clarification_question'], 'conversation_turn': res['conversation_turn'], 'latency_ms': res['latency_ms'], 'cache_hit': res.get('cache_hit', False)}, ensure_ascii=False)}\n\n"

        return _emit()

    def delete_conversation(self, tenant_id: str, user_id: str, conversation_id: str) -> None:
        self.state_store.delete(tenant_id, user_id, conversation_id)

    def health(self) -> dict:
        import statistics

        snapshot = self.corpus_cache.current()
        gen = self.corpus_cache.generator
        gen_health = (
            gen.health()
            if callable(getattr(gen, "health", None))
            else {"adapter": type(gen).__name__}
        )
        with self._lock:
            lats = list(self._latencies_ms)
            counts = dict(self._counts)
        p50 = round(statistics.median(lats), 2) if lats else 0.0
        p95 = round(sorted(lats)[int(0.95 * (len(lats) - 1))], 2) if lats else 0.0
        return {
            "status": "ok",
            "state_store": self.state_store_backend,
            "dense_backend": snapshot.dense_backend_type,
            "core_rbac_enabled": self.core_access_client is not None,
            "published_documents": snapshot.published_documents,
            "corpus_fingerprint": snapshot.fingerprint[:16],
            "counts": counts,
            "latency_ms": {"p50": p50, "p95": p95},
            "generator": gen_health,
        }


def build_live_query_service(
    runtime,
    *,
    generator=None,
    fallback_generator=None,
) -> LiveOnlineRagService | None:
    """Create a LiveOnlineRagService from a Runtime when online serving is enabled."""
    if os.environ.get("RAG_ENABLE_ONLINE_SERVING", "true").lower() in {"0", "false", "no"}:
        return None
    resilient = build_resilient_generator(
        generator=generator, fallback_generator=fallback_generator
    )
    if resilient is None:
        return None
    state_store, backend = build_state_store()
    cache = PublishedCorpusCache(
        documents=runtime.documents,
        indexing=runtime.indexing,
        ai_storage=runtime.ai_storage,
        encoder=runtime.encoder,
        generator=resilient,
        work_root=runtime.work_root,
        qdrant_index=getattr(runtime, "qdrant_index", None),
        reranker=build_reranker(),
        refresh_interval_seconds=float(
            os.environ.get("RAG_CORPUS_REFRESH_SECONDS", "5.0")
        ),
        enable_math_tool=os.environ.get("RAG_ENABLE_MATH_TOOL", "true").lower()
        not in {"0", "false", "no"},
        enable_visual_evidence=os.environ.get(
            "RAG_ENABLE_VISUAL_EVIDENCE", "false"
        ).lower()
        in {"1", "true", "yes"},
        enable_premise_verifier=os.environ.get(
            "RAG_ENABLE_PREMISE_VERIFIER", "true"
        ).lower()
        not in {"0", "false", "no"},
        enable_multihop_planner=os.environ.get(
            "RAG_ENABLE_MULTIHOP_PLANNER", "true"
        ).lower()
        not in {"0", "false", "no"},
        planner_always_plan=os.environ.get(
            "RAG_PLANNER_ALWAYS_PLAN", "true"
        ).lower()
        not in {"0", "false", "no"},
        enable_conversation_rewriter=os.environ.get(
            "RAG_ENABLE_CONVERSATION_REWRITER", "true"
        ).lower()
        not in {"0", "false", "no"},
        selective_thinking=os.environ.get(
            "RAG_SELECTIVE_THINKING", "false"
        ).lower()
        in {"1", "true", "yes"},
        thinking_max_tokens=int(os.environ.get("RAG_THINKING_MAX_TOKENS", "4096")),
    )
    allow_all_local = (
        os.environ.get("RAG_LOCAL_ALLOW_ALL_PUBLISHED", "false").lower()
        in {"1", "true", "yes"}
    )
    core_access_client = build_core_access_client()
    cache_ttl = int(os.environ.get("RAG_CACHE_TTL_SECONDS", "1800"))
    tenant_rpm = int(os.environ.get("RAG_TENANT_RPM_LIMIT", "120"))
    tenant_daily = int(os.environ.get("RAG_TENANT_DAILY_LIMIT", "5000"))
    user_rpm = int(os.environ.get("RAG_USER_RPM_LIMIT", "20"))
    if isinstance(state_store, RedisConversationStateStore):
        answer_cache: AnswerCache | None = (
            RedisAnswerCache(state_store._redis, ttl_seconds=cache_ttl)
            if cache_ttl > 0
            else None
        )
        quota_limiter: QuotaLimiter | None = RedisQuotaLimiter(
            state_store._redis,
            tenant_rpm=tenant_rpm,
            tenant_daily=tenant_daily,
            user_rpm=user_rpm,
        )
    else:
        answer_cache = (
            InMemoryTTLAnswerCache(ttl_seconds=cache_ttl) if cache_ttl > 0 else None
        )
        quota_limiter = InMemoryQuotaLimiter(
            tenant_rpm=tenant_rpm,
            tenant_daily=tenant_daily,
            user_rpm=user_rpm,
        )
    return LiveOnlineRagService(
        cache,
        state_store=state_store,
        state_store_backend=backend,
        allow_all_published_local=allow_all_local,
        core_access_client=core_access_client,
        answer_cache=answer_cache,
        quota_limiter=quota_limiter,
    )
