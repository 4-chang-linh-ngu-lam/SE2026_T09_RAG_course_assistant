from __future__ import annotations

import asyncio
import json
from typing import ClassVar
from uuid import uuid4

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rag.retrieval.retrieval import TextRetriever
from rag.search.retrieval_plan import SearchRequest

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient
from app.main import create_app
from app.modules.indexing.builder import retry_next_index
from app.modules.indexing.corpora import active_corpora
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.tutor.canonical_fallback import ensure_canonical_cache
from app.modules.tutor.generation import locate_citations
from app.modules.tutor.streaming import TurnResult
from app.runtime.rag_runtime import RagRuntime


class _WordCounter:
    identity: ClassVar = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _StubEncoder:
    counter = _WordCounter()
    identity: ClassVar = {
        "adapter": "test-stub-bge",
        "dimension": 16,
        "passage_prefix": "",
    }

    def encode(self, texts, **_kwargs):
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


def test_effective_llm_slots_policy():
    assert _base_settings(llama_mode="disabled").effective_llm_slots == 1
    assert (
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key="sk-test",
            llm_openrouter_provider="deepinfra",
            llm_openrouter_service_tier="flex",
            llm_openrouter_max_prompt_price="0.25",
            llm_openrouter_max_completion_price="1.00",
            ai_rag_workers=6,
        ).effective_llm_slots
        == 6
    )
    assert (
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key="sk-test",
            llm_openrouter_provider="deepinfra",
            llm_openrouter_service_tier="flex",
            llm_openrouter_max_prompt_price="0.25",
            llm_openrouter_max_completion_price="1.00",
            ai_rag_workers=12,
            ai_llm_slots=10,
        ).effective_llm_slots
        == 10
    )
    with pytest.raises(ValueError, match="only 1 slot"):
        _base_settings(
            llama_mode="local",
            llama_url="http://127.0.0.1:8080",
            llama_model_path="m.gguf",
            llama_server_path="llama-server",
            llama_model_repo="org/repo",
            llama_model_revision="r1",
            llama_model_variant="q4",
            llama_model_sha256="a" * 64,
            ai_llm_slots=2,
        )


def test_index_build_skips_gracefully_when_embedding_unconfigured(sqlite_db):
    doc_id, ver_id = uuid4(), uuid4()
    settings = _base_settings(ai_database_url=None)
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.database = sqlite_db
        app.state.runtime.store_canonical_records(ver_id, [{"page": 1, "text": "cached"}])
        resp = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/build",
            json={"document_id": str(doc_id)},
            headers={"X-Service-Key": "ai-internal-secret"},
        )
        assert resp.status_code == 202
        assert resp.headers["X-Index-Build-Status"] == "skipped_unconfigured"
        assert not app.state.runtime.has_canonical_records(ver_id)
        assert ver_id in app.state.runtime.versions_needing_rebuild()
        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, ver_id)
            assert row is not None
            assert row.status == IndexStatus.FAILED
            assert row.error_code == "INDEX_UNCONFIGURED"
            assert row.document_id == doc_id
            assert row.build_requested_at is not None


def test_index_build_publishes_corpus_and_loads_active_retriever(sqlite_db, tmp_path, monkeypatch):
    doc_id, ver_id = uuid4(), uuid4()
    class_id, school_id = uuid4(), uuid4()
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
        ai_embedding_variant="fp16",
    )
    stub_encoder = _StubEncoder()
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: stub_encoder)

    app = create_app(settings)
    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(doc_handler))
        app.state.database = sqlite_db
        app.state.document = HttpDocumentClient(http, settings)

        resp = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/build",
            json={"document_id": str(doc_id), "canonical_sha256": "b" * 64},
            headers={"X-Service-Key": "ai-internal-secret"},
        )
        assert resp.status_code == 202

        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, ver_id)
            assert row is not None
            assert row.status == IndexStatus.READY
            assert row.corpus_generation_id is not None
            assert row.build_requested_at is None  # built after the response, then cleared

        snapshot = GrantSnapshot(
            class_id=class_id,
            school_id=school_id,
            grants=(
                ActiveGrant(
                    document_id=doc_id,
                    document_version_id=ver_id,
                    source_id=str(ver_id),
                ),
            ),
        )
        corpora = list(active_corpora(sqlite_db, app.state.runtime, snapshot))
        assert len(corpora) == 1
        grant, retriever = corpora[0]
        assert isinstance(retriever, TextRetriever)
        allowed = set(retriever.children)
        retrieved = retriever.retrieve(
            SearchRequest("Quang hợp chuyển hóa năng lượng"),
            authorize=lambda: allowed,
        )
        assert retrieved["context"]["items"]
        assert grant.document_version_id == ver_id

        def build_again():
            response = client.post(
                f"/internal/v1/document-versions/{ver_id}/index/build",
                json={"document_id": str(doc_id), "canonical_sha256": "b" * 64},
                headers={"X-Service-Key": "ai-internal-secret"},
            )
            assert response.status_code == 202
            with sqlite_db.SessionLocal() as session:
                current = session.get(IndexedDocumentVersion, ver_id)
                return current.corpus_generation_id, current.artifact_path

        first_generation, first_path = build_again()
        assert first_generation == row.corpus_generation_id  # same source, current chunker
        # A corpus chunked by an older chunker (its manifest has no current
        # chunking_version) no longer loads. It is served like an unindexed
        # grant (no 503) and the next build replaces it.
        manifest_path = tmp_path / str(first_generation) / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest.pop("chunking_version")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert list(active_corpora(sqlite_db, app.state.runtime, snapshot)) == []
        assert not app.state.runtime.has_canonical_records(ver_id)
        client.portal.call(
            ensure_canonical_cache, sqlite_db, app.state.runtime, app.state.document, snapshot, "c1"
        )
        assert app.state.runtime.has_canonical_records(ver_id)
        rebuilt_generation, rebuilt_path = build_again()
        assert rebuilt_generation != first_generation and rebuilt_path != first_path
        assert len(list(active_corpora(sqlite_db, app.state.runtime, snapshot))) == 1
        client.portal.call(http.aclose)


def test_locate_citations_preserves_explicit_fallback_page():
    doc_id, ver_id = uuid4(), uuid4()
    class_id, school_id = uuid4(), uuid4()
    grant = ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id))
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))
    returned_page = {"value": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/v1/documents/locate":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "document_version_id": body["document_version_id"],
                    "source_id": body["source_id"],
                    "location": {
                        "document_name": "Giải tích",
                        "page": returned_page["value"],
                        "section": "Mục 3",
                    },
                },
            )
        return httpx.Response(404)

    settings = _base_settings(
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-secret",
        document_locate_path="/internal/v1/documents/locate",
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            doc_client = HttpDocumentClient(http, settings)
            runtime = RagRuntime(settings)
            from types import SimpleNamespace

            services = SimpleNamespace(document=doc_client, runtime=runtime, correlation_id="corr")
            # 1) When Document returns a different page from explicit fallback page,
            #    stale section from the wrong page must be cleared rather than misattributed.
            turn_mismatch = TurnResult(
                rendered={
                    "claims": [
                        {
                            "citations": [
                                {
                                    "source_id": str(ver_id),
                                    "quote": "Nội dung trang 7",
                                    "source_spans": [{"start": 0, "end": 16, "page": 7}],
                                }
                            ]
                        }
                    ]
                }
            )
            await locate_citations(services, turn_mismatch, snapshot)  # type: ignore[arg-type]
            assert turn_mismatch.rendered["claims"][0]["citations"][0]["location"] == {
                "document_name": "Giải tích",
                "page": 7,
            }

            # 2) When Document agrees on page 7, section metadata is preserved cleanly.
            returned_page["value"] = 7
            turn_match = TurnResult(
                rendered={
                    "claims": [
                        {
                            "citations": [
                                {
                                    "source_id": str(ver_id),
                                    "quote": "Nội dung trang 7",
                                    "source_spans": [{"start": 100, "end": 116, "page": 7}],
                                }
                            ]
                        }
                    ]
                }
            )
            await locate_citations(services, turn_match, snapshot)  # type: ignore[arg-type]
            assert turn_match.rendered["claims"][0]["citations"][0]["location"] == {
                "document_name": "Giải tích",
                "page": 7,
                "section": "Mục 3",
            }

    asyncio.run(run())


def test_multi_doc_retrieve_records_shares_query_cache_and_reranks_once_globally(
    sqlite_db, tmp_path, monkeypatch
):
    import threading

    from rag.indexing.canonical_text import PROJECTION_VERSION
    from rag.indexing.rag_corpus import TextDocument, build_corpus

    from app.modules.tutor.generation import _retrieve_records

    class CountingEncoder(_StubEncoder):
        def __init__(self):
            self.query_encode_calls = 0

        def encode(self, texts, **kwargs):
            if kwargs.get("role") == "query":
                self.query_encode_calls += 1
            return super().encode(texts, **kwargs)

    class ClassReranker:
        identity: ClassVar = {"kind": "class_reranker"}

        def __init__(self):
            self.calls = 0

        def score(self, _query, texts):
            self.calls += 1
            # Strongly prefer the document mentioning "quang hợp".
            return (
                np.asarray(
                    [10.0 if "quang hợp" in text.lower() else 0.1 for text in texts],
                    dtype=np.float32,
                ),
                {"items": len(texts)},
            )

    encoder = CountingEncoder()
    reranker = ClassReranker()
    doc1_id, ver1_id, gen1_id = uuid4(), uuid4(), uuid4()
    doc2_id, ver2_id, gen2_id = uuid4(), uuid4(), uuid4()
    root = tmp_path.resolve()
    dir1, dir2 = root / str(gen1_id), root / str(gen2_id)
    build_corpus(
        [TextDocument(str(ver1_id), "# Chương 1\n\nHô hấp tế bào giải phóng năng lượng ATP.\n")],
        dir1,
        encoder=encoder,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )
    build_corpus(
        [
            TextDocument(
                str(ver2_id), "# Chương 2\n\nQuang hợp hấp thụ năng lượng ánh sáng mặt trời.\n"
            )
        ],
        dir2,
        encoder=encoder,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )

    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                IndexedDocumentVersion(
                    document_version_id=ver1_id,
                    corpus_generation_id=gen1_id,
                    source_sha256="a" * 64,
                    artifact_path=str(dir1),
                    status=IndexStatus.READY,
                ),
                IndexedDocumentVersion(
                    document_version_id=ver2_id,
                    corpus_generation_id=gen2_id,
                    source_sha256="b" * 64,
                    artifact_path=str(dir2),
                    status=IndexStatus.READY,
                ),
            ]
        )

    settings = _base_settings(ai_database_url=None, ai_index_root=root)
    runtime = RagRuntime(settings)
    monkeypatch.setattr(runtime, "encoder", lambda: encoder)
    monkeypatch.setattr(runtime, "reranker", lambda: reranker)

    snapshot = GrantSnapshot(
        class_id=uuid4(),
        school_id=uuid4(),
        grants=(
            ActiveGrant(document_id=doc1_id, document_version_id=ver1_id, source_id=str(ver1_id)),
            ActiveGrant(document_id=doc2_id, document_version_id=ver2_id, source_id=str(ver2_id)),
        ),
    )
    items = _retrieve_records(
        sqlite_db,
        runtime,
        "Quang hợp là gì?",
        snapshot,
        threading.Event(),
    )
    assert items
    assert "Quang hợp" in items[0]["text"]
    assert encoder.query_encode_calls == 1
    assert reranker.calls == 1

    # Second call with identical query hits RagRuntime LRU query vector cache (0 extra encodes).
    items_repeat = _retrieve_records(
        sqlite_db,
        runtime,
        "Quang hợp là gì?",
        snapshot,
        threading.Event(),
    )
    assert [it["text"] for it in items_repeat] == [it["text"] for it in items]
    assert encoder.query_encode_calls == 1


def test_background_executor_saturation_does_not_block_interactive_executor():
    import threading

    settings = _base_settings(
        ai_rag_workers=2, ai_background_workers=1, ai_rag_admission_seconds=0.2
    )
    runtime = RagRuntime(settings)
    bg_started, bg_release = threading.Event(), threading.Event()

    def block_bg():
        bg_started.set()
        bg_release.wait(5)

    async def run():
        try:
            bg_task = asyncio.create_task(runtime.background_executor.run(block_bg))
            assert await asyncio.to_thread(bg_started.wait, 2)
            assert await runtime.executor.run(lambda: "interactive-ok") == "interactive-ok"
            bg_release.set()
            await bg_task
        finally:
            bg_release.set()
            await runtime.close()

    asyncio.run(run())


def test_retriever_cache_hit_does_not_block_while_other_generation_loads(tmp_path, monkeypatch):
    import threading

    from rag.indexing.canonical_text import PROJECTION_VERSION
    from rag.indexing.rag_corpus import TextDocument, build_corpus

    import app.runtime.rag_runtime as rt_mod

    encoder = _StubEncoder()
    gen1, gen2 = uuid4(), uuid4()
    root = tmp_path.resolve()
    dir1, dir2 = root / str(gen1), root / str(gen2)
    build_corpus(
        [TextDocument("s1", "# C1\n\nNội dung tài liệu một.\n")],
        dir1,
        encoder=encoder,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )
    build_corpus(
        [TextDocument("s2", "# C2\n\nNội dung tài liệu hai.\n")],
        dir2,
        encoder=encoder,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )

    runtime = RagRuntime(_base_settings(ai_database_url=None, ai_index_root=root))
    cached = runtime.retriever(gen1, dir1, encoder=encoder)

    real_load = rt_mod.load_retriever
    gen2_started, gen2_release = threading.Event(), threading.Event()

    def gated_load(path, **kwargs):
        if path == dir2:
            gen2_started.set()
            assert gen2_release.wait(5)
        return real_load(path, **kwargs)

    monkeypatch.setattr(rt_mod, "load_retriever", gated_load)

    loader_thread = threading.Thread(
        target=lambda: runtime.retriever(gen2, dir2, encoder=encoder),
    )
    loader_thread.start()
    try:
        assert gen2_started.wait(2)
        assert runtime.retriever(gen1, dir1, encoder=encoder) is cached
    finally:
        gen2_release.set()
        loader_thread.join(2)


def test_index_build_prewarms_retriever_cache_and_detects_manifest_edit(
    sqlite_db, tmp_path, monkeypatch
):
    from rag.retrieval.corpus import chunking_is_current

    doc_id, ver_id = uuid4(), uuid4()
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"type": "Text", "text": "Định lý Pytago trong tam giác vuông."}],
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
        ai_embedding_variant="fp16",
    )
    stub_encoder = _StubEncoder()
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: stub_encoder)

    app = create_app(settings)
    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(doc_handler))
        app.state.database = sqlite_db
        app.state.document = HttpDocumentClient(http, settings)
        resp = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/build",
            json={"document_id": str(doc_id)},
            headers={"X-Service-Key": "ai-internal-secret"},
        )
        assert resp.status_code == 202
        with sqlite_db.SessionLocal() as session:
            gen_id = session.get(IndexedDocumentVersion, ver_id).corpus_generation_id
        assert gen_id in app.state.runtime._retrievers
        gen_dir = tmp_path / str(gen_id)
        assert chunking_is_current(gen_dir)
        manifest = json.loads((gen_dir / "manifest.json").read_bytes())
        manifest.pop("chunking_version")
        (gen_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        assert not chunking_is_current(gen_dir)
        client.portal.call(http.aclose)


def test_ensure_canonical_cache_fetches_unindexed_grants_concurrently(sqlite_db):
    runtime = RagRuntime(_base_settings(ai_database_url=None))
    grants = tuple(
        ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id=f"s-{i}")
        for i in range(3)
    )
    snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=grants)
    in_flight = 0
    max_in_flight = 0

    class ConcurrentDocumentPort:
        async def canonical_artifact(self, grant: ActiveGrant, _corr: str) -> dict:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.04)
            in_flight -= 1
            return {
                "schema_version": "idp-canonical-1",
                "pages": [
                    {
                        "page_number": 1,
                        "blocks": [{"type": "Text", "text": f"Tài liệu {grant.source_id}."}],
                    }
                ],
            }

        def document_name(self, version_id):
            return f"Doc {version_id}"

    async def run():
        try:
            await ensure_canonical_cache(
                sqlite_db, runtime, ConcurrentDocumentPort(), snapshot, "c-conc"
            )
            assert max_in_flight >= 2
            assert all(runtime.has_canonical_records(g.document_version_id) for g in grants)
        finally:
            await runtime.close()

    asyncio.run(run())


def test_rag_runtime_close_drains_executors_before_closing_generator():
    runtime = RagRuntime(_base_settings(ai_database_url=None))
    events: list[str] = []

    class FakeGen:
        def close(self) -> None:
            events.append("generator_closed")

    runtime._pipeline = type("FakePipeline", (), {"generator": FakeGen()})()

    async def fake_exec_close():
        await asyncio.sleep(0.02)
        events.append("executor_closed")

    async def fake_bg_close():
        await asyncio.sleep(0.02)
        events.append("background_closed")

    runtime.executor.close = fake_exec_close  # type: ignore[method-assign]
    runtime.background_executor.close = fake_bg_close  # type: ignore[method-assign]

    asyncio.run(runtime.close())
    assert set(events[:2]) == {"executor_closed", "background_closed"}
    assert events[-1] == "generator_closed"


def test_encoder_change_rebuilds_and_serves_canonical_instead_of_503(
    sqlite_db, tmp_path, monkeypatch
):
    class _AltEncoder(_StubEncoder):
        identity: ClassVar = {
            "adapter": "test-alt-encoder",
            "dimension": 16,
            "passage_prefix": "",
        }

    doc_id, ver_id = uuid4(), uuid4()
    class_id, school_id = uuid4(), uuid4()
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"type": "Text", "text": "Nước sôi ở 100 độ C ở áp suất chuẩn."}],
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
        ai_embedding_variant="fp16",
    )
    active_encoder = {"value": _StubEncoder()}
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: active_encoder["value"])

    app = create_app(settings)
    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(doc_handler))
        app.state.database = sqlite_db
        app.state.document = HttpDocumentClient(http, settings)
        snapshot = GrantSnapshot(
            class_id=class_id,
            school_id=school_id,
            grants=(
                ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id)),
            ),
        )

        # Build with encoder A
        resp1 = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/build",
            json={"document_id": str(doc_id)},
            headers={"X-Service-Key": "ai-internal-secret"},
        )
        assert resp1.status_code == 202
        assert resp1.headers["X-Index-Build-Status"] == "queued"
        with sqlite_db.SessionLocal() as session:
            gen_a = session.get(IndexedDocumentVersion, ver_id).corpus_generation_id

        # Switch to encoder B while DB still points to READY generation from encoder A:
        # 1) Calling /index/build must rebuild (NOT return already_ready)!
        active_encoder["value"] = _AltEncoder()
        resp2 = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/build",
            json={"document_id": str(doc_id)},
            headers={"X-Service-Key": "ai-internal-secret"},
        )
        assert resp2.status_code == 202
        assert resp2.headers["X-Index-Build-Status"] == "queued"
        with sqlite_db.SessionLocal() as session:
            row_b = session.get(IndexedDocumentVersion, ver_id)
            gen_b = row_b.corpus_generation_id
            assert gen_b != gen_a
            assert row_b.status == IndexStatus.READY

        # 2) Switching back to encoder A without rebuilding first: active_corpora must NOT crash
        #    with 503; it marks INDEX_NEEDS_REBUILD and serves Canonical fallback cleanly!
        active_encoder["value"] = _StubEncoder()
        assert list(active_corpora(sqlite_db, app.state.runtime, snapshot)) == []
        with sqlite_db.SessionLocal() as session:
            marked = session.get(IndexedDocumentVersion, ver_id)
            assert marked.status == IndexStatus.FAILED
            assert marked.error_code == "INDEX_NEEDS_REBUILD"
        turn_records = client.portal.call(
            ensure_canonical_cache, sqlite_db, app.state.runtime, app.state.document, snapshot, "c2"
        )
        assert ver_id in turn_records
        assert app.state.runtime.has_canonical_records(ver_id)

        # A different process sees no in-memory marker and recovers from the DB alone.
        worker_runtime = RagRuntime(settings)
        assert not worker_runtime.versions_needing_rebuild()
        try:
            client.portal.call(
                retry_next_index, sqlite_db, worker_runtime, app.state.document, "worker"
            )
            with sqlite_db.SessionLocal() as session:
                rebuilt = session.get(IndexedDocumentVersion, ver_id)
                assert rebuilt.status == IndexStatus.READY
                assert rebuilt.corpus_generation_id not in (gen_a, gen_b)
                assert rebuilt.retry_after is None
        finally:
            client.portal.call(worker_runtime.close)
            client.portal.call(http.aclose)


def test_canonical_cache_refetches_when_document_reports_a_new_digest(sqlite_db):
    """ai-worker never sees grant-invalidation; the digest from active-grants
    is what tells it that a version's canonical changed (held blocks approved)."""
    runtime = RagRuntime(_base_settings(ai_database_url=None))
    grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s-1")
    vid = grant.document_version_id
    content = {"text": "Nội dung cũ trước khi duyệt."}
    fetches: list[str] = []

    class DocumentPort:
        async def canonical_artifact(self, _grant: ActiveGrant, correlation_id: str) -> dict:
            fetches.append(correlation_id)
            return {
                "schema_version": "idp-canonical-1",
                "pages": [
                    {"page_number": 1, "blocks": [{"type": "Text", "text": content["text"]}]}
                ],
            }

        def document_name(self, _version_id):
            return "Tài liệu"

    def snapshot(digest: str | None) -> GrantSnapshot:
        hashes = ((vid, digest),) if digest is not None else ()
        return GrantSnapshot(
            class_id=uuid4(), school_id=uuid4(), grants=(grant,), canonical_hashes=hashes
        )

    async def run():
        try:
            first = await ensure_canonical_cache(
                sqlite_db, runtime, DocumentPort(), snapshot("a" * 64), "c1"
            )
            assert "cũ" in first[vid][0]["text"]
            await ensure_canonical_cache(
                sqlite_db, runtime, DocumentPort(), snapshot("a" * 64), "c2"
            )
            # A Document that does not report a digest still reuses the cache.
            await ensure_canonical_cache(sqlite_db, runtime, DocumentPort(), snapshot(None), "c3")
            assert fetches == ["c1"]

            content["text"] = "Nội dung mới đã được giáo viên duyệt."
            fresh = await ensure_canonical_cache(
                sqlite_db, runtime, DocumentPort(), snapshot("b" * 64), "c4"
            )
            assert fetches == ["c1", "c4"]
            assert "mới" in fresh[vid][0]["text"]
            assert "mới" in runtime.canonical_records(vid, "b" * 64)[0]["text"]
            # Records filed under another digest are stale: dropped, never served.
            assert runtime.canonical_records(vid, "a" * 64) == []
            assert not runtime.has_canonical_records(vid)
        finally:
            await runtime.close()

    asyncio.run(run())


def test_build_requests_queue_versions_and_keep_ready_rows_serving(sqlite_db):
    from app.modules.indexing.service import (
        claim_rebuild,
        complete_build,
        finish_unbuildable,
        request_build,
    )

    doc, new_ver, ready_ver, generation = uuid4(), uuid4(), uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=ready_ver,
                document_id=doc,
                status=IndexStatus.READY,
                corpus_generation_id=generation,
                artifact_path=f"/index/{generation}",
                source_sha256="c" * 64,
            )
        )
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, new_ver, document_id=doc, canonical_sha256="a" * 64)
        request_build(session, ready_ver, document_id=doc, canonical_sha256="b" * 64)
    with sqlite_db.SessionLocal() as session:
        queued = session.get(IndexedDocumentVersion, new_ver)
        assert queued.status == IndexStatus.FAILED
        assert queued.error_code == "INDEX_NEEDS_REBUILD"
        assert queued.source_sha256 == "a" * 64
        assert queued.build_requested_at is not None
        serving = session.get(IndexedDocumentVersion, ready_ver)
        assert serving.status == IndexStatus.READY
        assert serving.corpus_generation_id == generation
        assert serving.build_requested_at is not None

    claims = {}
    for _ in range(2):
        claim = claim_rebuild(sqlite_db, 60)
        assert claim is not None
        claims[claim[1]] = claim
    assert set(claims) == {new_ver, ready_ver}
    assert claim_rebuild(sqlite_db, 60) is None  # both are leased

    # Document republishes while the READY version is being rebuilt: that newer
    # request survives the completion of the build that started before it.
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, ready_ver, document_id=doc)
    _, _, lease, requested_at = claims[ready_ver]
    complete_build(sqlite_db, ready_ver, lease, requested_at)
    with sqlite_db.SessionLocal() as session:
        serving = session.get(IndexedDocumentVersion, ready_ver)
        assert serving.build_requested_at is not None and serving.retry_after is None

    _, _, lease, requested_at = claims[new_ver]
    finish_unbuildable(sqlite_db, new_ver, lease, "INDEX_SOURCE_UNAVAILABLE", requested_at)
    with sqlite_db.SessionLocal() as session:
        done = session.get(IndexedDocumentVersion, new_ver)
        assert done.error_code == "INDEX_SOURCE_UNAVAILABLE"
        assert done.build_requested_at is None and done.retry_after is None

    again = claim_rebuild(sqlite_db, 60)
    assert again is not None and again[1] == ready_ver
    complete_build(sqlite_db, ready_ver, again[2], again[3])
    assert claim_rebuild(sqlite_db, 60) is None

    # A later publish event queues the unbuildable version again.
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, new_ver, document_id=doc)
    retried = claim_rebuild(sqlite_db, 60)
    assert retried is not None and retried[1] == new_ver


def test_granted_version_without_index_row_is_queued_for_the_worker(sqlite_db):
    """A lost publish event no longer leaves a version unindexed for good."""
    runtime = RagRuntime(_base_settings(ai_database_url=None))
    grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s-1")
    vid = grant.document_version_id
    snapshot = GrantSnapshot(
        class_id=uuid4(), school_id=uuid4(), grants=(grant,), canonical_hashes=((vid, "d" * 64),)
    )
    try:
        assert list(active_corpora(sqlite_db, runtime, snapshot)) == []
        with sqlite_db.SessionLocal.begin() as session:
            row = session.get(IndexedDocumentVersion, vid)
            assert row.status == IndexStatus.FAILED
            assert row.error_code == "INDEX_NEEDS_REBUILD"
            assert row.document_id == grant.document_id
            assert row.source_sha256 == "d" * 64
            assert row.build_requested_at is not None
            # The worker found the source unusable: later turns leave the row alone.
            row.error_code = "INDEX_EMPTY_SOURCE"
            row.build_requested_at = None
        assert list(active_corpora(sqlite_db, runtime, snapshot)) == []
        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, vid)
            assert row.error_code == "INDEX_EMPTY_SOURCE" and row.build_requested_at is None
    finally:
        asyncio.run(runtime.close())


def test_index_build_without_inline_execution_waits_for_the_worker(
    sqlite_db, tmp_path, monkeypatch
):
    doc_id, ver_id = uuid4(), uuid4()
    index_root = tmp_path / "index"
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"type": "Text", "text": "Lực ma sát cản trở chuyển động tương đối."}],
            }
        ],
    }

    def doc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/internal/v1/documents/{doc_id}/versions/{ver_id}/canonical":
            return httpx.Response(200, json=canonical)
        return httpx.Response(404)

    settings = _base_settings(
        ai_database_url=None,
        ai_inline_quiz_execution=False,
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-secret",
        ai_index_root=index_root,
        ai_embedding_model_path=tmp_path / "model.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="BAAI/bge-m3",
        ai_embedding_revision="rev1",
        ai_embedding_variant="fp16",
    )
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: _StubEncoder())
    index_root.mkdir()
    app = create_app(settings)
    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(doc_handler))
        app.state.database = sqlite_db
        app.state.document = HttpDocumentClient(http, settings)
        try:
            for _ in range(2):  # a retried event does not start a second build
                resp = client.post(
                    f"/internal/v1/document-versions/{ver_id}/index/build",
                    json={"document_id": str(doc_id), "canonical_sha256": "e" * 64},
                    headers={"X-Service-Key": "ai-internal-secret"},
                )
                assert resp.status_code == 202
                assert resp.headers["X-Index-Build-Status"] == "queued"
            with sqlite_db.SessionLocal() as session:
                row = session.get(IndexedDocumentVersion, ver_id)
                assert row.status == IndexStatus.FAILED and row.build_requested_at is not None
            assert not list(index_root.iterdir())  # nothing was built inside the request

            worker_runtime = RagRuntime(settings)
            try:
                client.portal.call(
                    retry_next_index, sqlite_db, worker_runtime, app.state.document, "worker"
                )
                client.portal.call(
                    retry_next_index, sqlite_db, worker_runtime, app.state.document, "worker"
                )
            finally:
                client.portal.call(worker_runtime.close)
            with sqlite_db.SessionLocal() as session:
                row = session.get(IndexedDocumentVersion, ver_id)
                assert row.status == IndexStatus.READY
                assert row.build_requested_at is None and row.retry_after is None
            generations = [p for p in index_root.iterdir() if p.is_dir()]
            assert len(generations) == 1
        finally:
            client.portal.call(http.aclose)
