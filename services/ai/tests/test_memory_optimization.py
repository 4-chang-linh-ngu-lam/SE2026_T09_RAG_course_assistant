from __future__ import annotations

import asyncio
import time
from threading import Lock
from types import SimpleNamespace
from typing import ClassVar
from uuid import uuid4

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.integrations.document_client import HttpDocumentClient
from app.main import create_app
from app.modules.indexing.builder import request_index_build, retry_next_index
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.runtime.rag_runtime import RagRuntime


class _WordCounter:
    identity: ClassVar = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _RecordingEncoder:
    counter = _WordCounter()
    identity: ClassVar = {
        "adapter": "test-stub-bge",
        "dimension": 16,
        "passage_prefix": "",
    }

    def __init__(self) -> None:
        self.batch_sizes: list[int] = []

    def encode(self, texts, **kwargs):
        if "batch_size" in kwargs and kwargs.get("role") == "passage":
            self.batch_sizes.append(kwargs["batch_size"])
        vectors = np.ones((len(texts), 16), dtype=np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors, {"items": len(texts)}


def _base_settings(**overrides) -> Settings:
    defaults = {
        "ai_environment": "local_dev",
        "ai_database_url": "postgresql+psycopg://postgres:postgres@localhost:5432/test_ai",
        "core_api_url": "http://127.0.0.1:8000",
        "core_service_key": "core-secret",
        "ai_internal_service_secret": "ai-internal-secret",
        "document_mode": "disabled",
        "learning_mode": "disabled",
        "llama_mode": "disabled",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_memory_settings_defaults_and_bounds():
    defaults = _base_settings()
    assert defaults.ai_embedding_batch_size == 4
    assert defaults.ai_max_cached_retrievers == 32
    assert defaults.ai_max_cached_canonical == 64
    assert defaults.ai_max_cached_query_vectors == 256
    assert defaults.ai_model_idle_unload_seconds == 0.0

    with pytest.raises(ValueError):
        _base_settings(ai_embedding_batch_size=0)
    with pytest.raises(ValueError):
        _base_settings(ai_max_cached_retrievers=0)
    with pytest.raises(ValueError):
        _base_settings(ai_max_cached_query_vectors=8)
    with pytest.raises(ValueError):
        _base_settings(ai_model_idle_unload_seconds=-1.0)


def test_runtime_respects_configured_cache_limits():
    runtime = RagRuntime(
        _base_settings(
            ai_database_url=None,
            ai_max_cached_retrievers=2,
            ai_max_cached_canonical=2,
            ai_max_cached_query_vectors=16,
        )
    )
    try:
        r_ids = [uuid4(), uuid4(), uuid4()]
        for gid in r_ids:
            runtime.store_retriever(gid, SimpleNamespace(reranker=None))  # type: ignore[arg-type]
        assert list(runtime._retrievers.keys()) == r_ids[1:]

        c_ids = [uuid4(), uuid4(), uuid4()]
        for vid in c_ids:
            runtime.store_canonical_records(vid, [{"page": 1, "text": "x"}])
        assert not runtime.has_canonical_records(c_ids[0])
        assert runtime.has_canonical_records(c_ids[1])
        assert runtime.has_canonical_records(c_ids[2])

        runtime.store_query_vectors({("p1", f"q-{i}"): [float(i)] for i in range(18)})
        assert len(runtime._query_vectors) == 16
        assert ("p1", "q-0") not in runtime._query_vectors
        assert ("p1", "q-17") in runtime._query_vectors
    finally:
        asyncio.run(runtime.close())


def test_idle_model_unload_releases_models_and_retrievers_safely(tmp_path, monkeypatch):
    import app.runtime.rag_runtime as rag_runtime_mod

    model_path = tmp_path / "model.onnx"
    tok_path = tmp_path / "tokenizer.json"
    model_path.write_bytes(b"stub")
    tok_path.write_text("{}", encoding="utf-8")

    created: list[object] = []

    class _FakeOnnx:
        def __init__(self, *_args, **_kwargs):
            created.append(self)

    monkeypatch.setattr(rag_runtime_mod, "OnnxBgeM3", _FakeOnnx)

    runtime = RagRuntime(
        _base_settings(
            ai_database_url=None,
            ai_index_root=tmp_path,
            ai_embedding_model_path=model_path,
            ai_embedding_tokenizer_path=tok_path,
            ai_embedding_repo="BAAI/bge-m3",
            ai_embedding_revision="r1",
            ai_embedding_variant="onnx",
            ai_model_idle_unload_seconds=60.0,
        )
    )
    try:
        enc = runtime.encoder()
        assert len(created) == 1
        fake_reranker = object()
        runtime._reranker = fake_reranker  # type: ignore[assignment]
        base_time = time.monotonic()
        runtime._encoder_last_used = base_time
        runtime._reranker_last_used = base_time
        gid = uuid4()
        runtime.store_retriever(gid, SimpleNamespace(encoder=enc, reranker=fake_reranker))  # type: ignore[arg-type]

        # Disabled threshold is a no-op
        assert runtime.maybe_unload_idle_models(idle_seconds=0.0, now=base_time + 500) == {
            "encoder": False,
            "reranker": False,
        }
        assert runtime._encoder is enc

        # Not yet idle long enough
        assert runtime.maybe_unload_idle_models(idle_seconds=60.0, now=base_time + 10) == {
            "encoder": False,
            "reranker": False,
        }
        assert runtime._encoder is enc

        # Busy inflight retriever blocks unload even past threshold
        runtime._retriever_inflight[uuid4()] = Lock()
        assert runtime.is_busy()
        assert runtime.maybe_unload_idle_models(idle_seconds=60.0, now=base_time + 120) == {
            "encoder": False,
            "reranker": False,
        }
        runtime._retriever_inflight.clear()

        # Busy executor blocks unload
        with runtime.executor._active_lock:
            runtime.executor._active = 1
        assert runtime.is_busy()
        assert runtime.maybe_unload_idle_models(idle_seconds=60.0, now=base_time + 120) == {
            "encoder": False,
            "reranker": False,
        }
        with runtime.executor._active_lock:
            runtime.executor._active = 0

        # Idle past threshold -> unloads models AND clears retriever strong references
        result = runtime.maybe_unload_idle_models(idle_seconds=60.0, now=time.monotonic() + 120)
        assert result == {"encoder": True, "reranker": True}
        assert runtime._encoder is None
        assert runtime._reranker is None
        assert runtime._retrievers == {}

        # Next encoder() call cleanly reloads a fresh instance
        reloaded = runtime.encoder()
        assert len(created) == 2
        assert reloaded is not enc
    finally:
        asyncio.run(runtime.close())


def test_worker_retry_next_index_skips_retriever_cache_and_reranker(
    sqlite_db, tmp_path, monkeypatch, ai_service_auth
):
    doc_id, ver_id = uuid4(), uuid4()
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "SectionHeader", "text": "Chương 1. Quang hợp"},
                    {
                        "type": "Text",
                        "text": "Quang hợp chuyển hóa năng lượng ánh sáng thành năng lượng hóa học.",
                    },
                ],
            }
        ],
    }

    def doc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/internal/v1/documents/{doc_id}/versions/{ver_id}/canonical":
            return httpx.Response(200, json=canonical)
        return httpx.Response(404)

    settings = _base_settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-secret",
        ai_index_root=tmp_path,
        ai_embedding_model_path=tmp_path / "model.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="BAAI/bge-m3",
        ai_embedding_revision="rev1",
        ai_embedding_variant="onnx",
        ai_embedding_batch_size=2,
        **ai_service_auth,
    )
    stub_encoder = _RecordingEncoder()
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: stub_encoder)

    reranker_calls = 0

    def spy_try_reranker(_self):
        nonlocal reranker_calls
        reranker_calls += 1

    monkeypatch.setattr(RagRuntime, "try_reranker", spy_try_reranker)

    runtime = RagRuntime(settings)

    async def exercise():
        from unittest.mock import AsyncMock

        http = httpx.AsyncClient(transport=httpx.MockTransport(doc_handler))
        document = HttpDocumentClient(http, settings)
        document.canonical_artifact = AsyncMock(return_value=canonical)  # type: ignore[method-assign]
        try:
            outcome = await request_index_build(
                sqlite_db,
                runtime,
                document_id=doc_id,
                document_version_id=ver_id,
                canonical_sha256="c" * 64,
            )
            assert outcome == "queued"
            await retry_next_index(
                sqlite_db,
                runtime,
                document,
                "worker-corr",
                cache_retriever=False,
                load_reranker=False,
            )
        finally:
            await http.aclose()
            await runtime.close()

    asyncio.run(exercise())
    assert reranker_calls == 0
    assert runtime._retrievers == {}
    assert stub_encoder.batch_sizes == [2]
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, ver_id)
        assert row is not None
        assert row.status == IndexStatus.READY


def test_lifespan_starts_and_cancels_idle_reaper():
    app = create_app(_base_settings(ai_database_url=None, ai_model_idle_unload_seconds=10.0))
    with TestClient(app) as client:
        resp = client.get("/health/live")
        assert resp.status_code == 200


def test_quiz_and_learning_corpus_reads_never_load_onnx_models(sqlite_db, tmp_path):
    from hashlib import sha256

    from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
    from rag.indexing.canonical_text import PROJECTION_VERSION
    from rag.indexing.rag_corpus import TextDocument, build_corpus

    from app.integrations.document_client import ActiveGrant, GrantSnapshot
    from app.modules.quiz.service import load_quiz_units
    from app.modules.tutor.canonical_fallback import ensure_canonical_cache

    doc_id, ver_id, gen_id = uuid4(), uuid4(), uuid4()
    class_id, school_id = uuid4(), uuid4()
    src = TextDocument(
        source_id=str(ver_id),
        text="# Chương 1. Dao động điều hòa\n\nDao động điều hòa là dao động có li độ biến thiên theo hàm cosin theo thời gian.",
    )
    build_enc = _RecordingEncoder()
    build_corpus([src], tmp_path / str(gen_id), encoder=build_enc, source_projection=PROJECTION_VERSION)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=ver_id,
                document_id=doc_id,
                status=IndexStatus.READY,
                corpus_generation_id=gen_id,
                artifact_path=str(tmp_path / str(gen_id)),
                source_sha256=sha256(src.text.encode()).hexdigest(),
            )
        )

    settings = _base_settings(ai_database_url=None, ai_index_root=tmp_path)
    runtime = RagRuntime(settings)
    try:
        def fail(*_a, **_kw):
            raise AssertionError("ONNX models must not be loaded when reading quiz units")

        runtime.encoder = fail  # type: ignore[method-assign]
        runtime.try_encoder = fail  # type: ignore[method-assign]
        runtime.reranker = fail  # type: ignore[method-assign]
        runtime.try_reranker = fail  # type: ignore[method-assign]

        grant = ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id))
        snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))

        class _NoFetchDoc:
            async def canonical_artifact(self, _g, _c):
                raise AssertionError("Ready indexed version must not fetch canonical")

        canonical = asyncio.run(
            ensure_canonical_cache(
                sqlite_db, runtime, _NoFetchDoc(), snapshot, "c-zero", require_encoder=False
            )
        )
        assert canonical == {}
        assert runtime._retrievers == {}

        spec = parse_quiz_spec(
            {
                "class_id": str(class_id),
                "purpose": "PRACTICE",
                "grade": 10,
                "subject": "Vật lí",
                "language": "vi",
                "scope": [{"document_version_id": str(ver_id), "section_paths": []}],
                "matrix": [],
                "content": "mixed",
            }
        )
        units = load_quiz_units(sqlite_db, runtime, snapshot, spec, canonical)
        assert units
        assert runtime._retrievers == {}
    finally:
        asyncio.run(runtime.close())


def test_background_executor_unblocks_idle_unload_and_clears_secondary_caches(tmp_path, monkeypatch):
    import app.runtime.rag_runtime as rag_runtime_mod
    from app.modules.tutor.canonical_fallback import _record_term_stats, clear_canonical_term_cache

    model_path = tmp_path / "model.onnx"
    tok_path = tmp_path / "tokenizer.json"
    model_path.write_bytes(b"stub")
    tok_path.write_text("{}", encoding="utf-8")

    class _FakeOnnx:
        pass

    monkeypatch.setattr(rag_runtime_mod, "OnnxBgeM3", lambda *_a, **_kw: _FakeOnnx())
    runtime = RagRuntime(
        _base_settings(
            ai_database_url=None,
            ai_index_root=tmp_path,
            ai_embedding_model_path=model_path,
            ai_embedding_tokenizer_path=tok_path,
            ai_embedding_repo="BAAI/bge-m3",
            ai_embedding_revision="r1",
            ai_embedding_variant="onnx",
            ai_model_idle_unload_seconds=60.0,
        )
    )
    try:
        runtime.encoder()
        vid, gid = uuid4(), uuid4()
        runtime.store_canonical_records(vid, [{"page": 1, "text": "x"}])
        runtime.store_source_texts(gid, {"s": "body"})
        runtime.store_query_vectors({("p1", "q"): [1.0]})
        runtime.update_quiz_facts({"k": [{"statement": "s"}]})
        clear_canonical_term_cache()
        _record_term_stats("nội dung thử nghiệm cho canonical term cache")
        assert _record_term_stats.cache_info().currsize == 1

        # An active LLM quiz job on background_executor must NOT pin ONNX/secondary caches in memory.
        with runtime.background_executor._active_lock:
            runtime.background_executor._active = 1
        assert not runtime.is_busy()
        res = runtime.maybe_unload_idle_models(idle_seconds=60.0, now=time.monotonic() + 120)
        assert res == {"encoder": True, "reranker": False}
        assert runtime._encoder is None
        assert runtime._source_texts == {}
        assert runtime._canonical_records == {}
        assert runtime._query_vectors == {}
        assert runtime._quiz_facts == {}
        assert _record_term_stats.cache_info().currsize == 0
        with runtime.background_executor._active_lock:
            runtime.background_executor._active = 0

        # Active index_executor or hold_models() still prevents unload cleanly.
        runtime.encoder()
        with runtime.index_executor._active_lock:
            runtime.index_executor._active = 1
        assert runtime.is_busy()
        assert runtime.maybe_unload_idle_models(idle_seconds=60.0, now=time.monotonic() + 120) == {
            "encoder": False,
            "reranker": False,
        }
        with runtime.index_executor._active_lock:
            runtime.index_executor._active = 0

        with runtime.hold_models():
            assert runtime.is_busy()
            assert runtime.maybe_unload_idle_models(idle_seconds=60.0, now=time.monotonic() + 120) == {
                "encoder": False,
                "reranker": False,
            }
    finally:
        asyncio.run(runtime.close())


def test_inline_index_build_skips_reranker_and_worker_sizes_single_pools(monkeypatch):
    import app.modules.indexing.router as indexing_router

    captured: dict = {}

    async def fake_retry_next_index(_db, _rt, _doc, _corr, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(indexing_router, "retry_next_index", fake_retry_next_index)
    worker_runtime = RagRuntime(
        _base_settings(ai_database_url=None, ai_rag_workers=8),
        process_role="worker",
    )
    try:
        assert worker_runtime.executor._pool._max_workers == 1  # type: ignore[attr-defined]
        assert worker_runtime.executor._capacity._value == 1  # type: ignore[attr-defined]
        assert worker_runtime.retrieval_pool._max_workers == 1  # type: ignore[attr-defined]
        fake_api = SimpleNamespace(
            require_db=lambda: object(),
            runtime=worker_runtime,
            document=object(),
            correlation_id="c-inline",
        )
        asyncio.run(indexing_router._build_inline(fake_api))  # type: ignore[arg-type]
        assert captured == {"load_reranker": False}
    finally:
        asyncio.run(worker_runtime.close())
