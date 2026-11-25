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
            llm_api_base="https://api.example.com",
            llm_api_key="sk-test",
            ai_rag_workers=6,
        ).effective_llm_slots
        == 6
    )
    assert (
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://api.example.com",
            llm_api_key="sk-test",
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
        assert resp.status_code == 204
        assert not app.state.runtime.has_canonical_records(ver_id)


def test_index_build_publishes_corpus_and_loads_active_retriever(
    sqlite_db, tmp_path, monkeypatch
):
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
        assert resp.status_code == 204

        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, ver_id)
            assert row is not None
            assert row.status == IndexStatus.READY
            assert row.corpus_generation_id is not None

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
            assert response.status_code == 204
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
                    "location": {"document_name": "Giải tích", "page": 1, "section": "Mục 3"},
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
            turn = TurnResult(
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
            await locate_citations(services, turn, snapshot)  # type: ignore[arg-type]
            assert turn.rendered["claims"][0]["citations"][0]["location"] == {
                "document_name": "Giải tích",
                "page": 7,
                "section": "Mục 3",
            }

    asyncio.run(run())
