from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from functools import partial
from typing import ClassVar
from uuid import uuid4

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rag.retrieval.retrieval import TextRetriever
from rag.search.retrieval_plan import SearchRequest

from app.common.errors import AppError
from app.common.logging import SAFE_EVENTS
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient
from app.main import create_app
from app.modules.indexing.builder import (
    _SAFE_BUILD_FAILURE_EVENTS,
    _safe_build_failure_code,
    build_and_publish_version,
)
from app.modules.indexing.corpora import active_corpora
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.tutor.canonical_fallback import ensure_canonical_cache
from app.modules.tutor.generation import locate_citations
from app.modules.tutor.streaming import TurnResult
from app.runtime.openrouter_budget import create_openrouter_budget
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


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ValueError("Embedding response dimensions or values are invalid"), "embedding_dimensions_invalid"),
        (ValueError("Embedding response model differs from the configured corpus identity"), "embedding_model_mismatch"),
        (ValueError("Embedding response model omitted its provider namespace"), "embedding_model_alias_unqualified"),
        (ValueError("Embedding response count mismatch"), "embedding_item_count_mismatch"),
        (ValueError("Embedding response indexes are invalid"), "embedding_indexes_invalid"),
        (ValueError("Embedding vector has invalid norm"), "embedding_vector_norm_invalid"),
        (ValueError("Embedding usage unavailable; reservation held"), "embedding_usage_unavailable"),
        (ValueError("Embedding provider unavailable; reservation held"), "embedding_transport_failed"),
        (ValueError("OpenRouter requests-per-minute limit is active"), "external_budget_rate_limit"),
        (ValueError("untrusted document text must not be logged"), "corpus_validation_or_embedding_failed"),
        (OSError("private path must not be logged"), "corpus_io_or_embedding_failed"),
    ],
)
def test_safe_build_failure_code_never_exposes_exception_message(error, expected):
    failure_code = _safe_build_failure_code(error)
    assert failure_code == expected
    assert _SAFE_BUILD_FAILURE_EVENTS[failure_code] in SAFE_EVENTS


def _base_settings(service_auth=None, **overrides) -> Settings:
    defaults = {
        "ai_environment": "local_dev",
        "ai_database_url": "postgresql+psycopg://postgres:postgres@localhost:5432/test_ai",
        "core_api_url": "http://127.0.0.1:8000",
        "document_mode": "disabled",
        "learning_mode": "disabled",
        "llama_mode": "disabled",
    }
    defaults.update(overrides)
    return service_auth.settings(**defaults) if service_auth is not None else Settings(**defaults)


def test_cloud_run_ai_profile_rejects_local_neural_runtime_and_artifacts():
    common = {
        "cloud_run_iam_auth_enabled": True,
        "ai_index_storage_backend": "gcs",
        "ai_index_gcs_bucket_name": "lumi-mvp-ai",
        "ai_budget_ledger_backend": "postgres",
        "ai_database_url": "postgresql+psycopg://user:password@localhost:5432/ai",
    }
    with pytest.raises(ValueError, match="cannot run local neural inference"):
        Settings(**common, llama_mode="local")
    with pytest.raises(ValueError, match="cannot load local neural model artifacts"):
        Settings(**common, llama_mode="disabled", ai_embedding_model_path="/models/local.onnx")


def test_cloud_run_mistral_ocr_profile_requires_shared_openrouter_budget_and_approval(tmp_path):
    common = {
        "cloud_run_iam_auth_enabled": True,
        "ai_index_storage_backend": "gcs",
        "ai_index_gcs_bucket_name": "lumi-mvp-ai",
        "ai_budget_ledger_backend": "postgres",
        "ai_database_url": "postgresql+psycopg://user:password@localhost:5432/ai",
        "llama_mode": "disabled",
        "ai_ocr_backend": "external",
        "ai_ocr_external_endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "ai_ocr_external_api_key": "test-only-key",
        "ai_ocr_external_model": "mistralai/mistral-small-3.2-24b-instruct",
        "ai_ocr_external_provider": "openrouter",
        "ai_ocr_external_price_per_page_usd": "0.002",
        "ai_ocr_external_rpm_limit": 1,
        "ai_ocr_external_quota_verified": True,
        "ai_ocr_external_billing_safety_confirmed": True,
        "ai_ocr_external_maximum_price_guaranteed": True,
        "ai_external_provider_approved": True,
        "ai_openrouter_local_rate_limits_enforced": True,
        "ai_openrouter_billing_safety_confirmed": True,
        "ai_openrouter_max_requests_per_minute": 1,
        "ai_openrouter_max_concurrent_requests": 1,
        "ai_openrouter_provider_rpm_limit": 1,
        "ai_openrouter_provider_tpm_limit": 25_000,
    }
    with pytest.raises(ValueError, match="per-page ceiling"):
        Settings(**common)
    common["ai_ocr_external_price_per_page_usd"] = "0.0023192"
    assert Settings(**common).ai_ocr_backend == "external"
    local = Settings(
        **{
            **common,
            "cloud_run_iam_auth_enabled": False,
            "ai_index_storage_backend": "local",
            "ai_index_gcs_bucket_name": None,
            "ai_budget_ledger_backend": "sqlite",
            "ai_database_url": None,
            "ai_index_root": tmp_path,
            "lumi_environment": "testing",
            "ai_environment": "testing",
        }
    )
    budget = create_openrouter_budget(local)
    assert budget.budget_usd == Decimal("2.50")
    assert budget.prompt_price == Decimal("0.075")
    assert budget.completion_price == Decimal("0.20")


def _build_for_test(client, database, runtime, document, document_id, version_id):
    return client.portal.call(
        partial(
            build_and_publish_version,
            database,
            runtime,
            document,
            document_id=document_id,
            document_version_id=version_id,
            correlation_id=str(uuid4()),
        )
    )


def test_effective_llm_slots_policy():
    assert _base_settings(llama_mode="disabled").effective_llm_slots == 1
    assert (
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://api.example.com",
            llm_api_key="sk-test",
            ai_external_provider_approved=True,
            ai_external_provider_name="example",
            ai_external_max_prompt_price_per_million=0.50,
            ai_external_max_completion_price_per_million=1.00,
            ai_external_provider_quota_verified=True,
            ai_external_provider_rpm_limit=60,
            ai_external_provider_tpm_limit=1_000_000,
            ai_external_billing_safety_confirmed=True,
            ai_index_root="/tmp/lumi-ai-index-test",
            ai_rag_workers=6,
        ).effective_llm_slots
        == 6
    )
    assert (
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://api.example.com",
            llm_api_key="sk-test",
            ai_external_provider_approved=True,
            ai_external_provider_name="example",
            ai_external_max_prompt_price_per_million=0.50,
            ai_external_max_completion_price_per_million=1.00,
            ai_external_provider_quota_verified=True,
            ai_external_provider_rpm_limit=60,
            ai_external_provider_tpm_limit=1_000_000,
            ai_external_billing_safety_confirmed=True,
            ai_index_root="/tmp/lumi-ai-index-test",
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
        result = _build_for_test(
            client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
        )
        assert result == "skipped_unconfigured"
        assert not app.state.runtime.has_canonical_records(ver_id)
        assert ver_id in app.state.runtime.versions_needing_rebuild()
        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, ver_id)
            assert row is not None
            assert row.status == IndexStatus.FAILED
            assert row.error_code == "INDEX_UNCONFIGURED"
            assert row.document_id == doc_id


def test_active_corpus_requires_exact_document_index_ref(
    sqlite_db, tmp_path, monkeypatch
):
    document_id, version_id = uuid4(), uuid4()
    settings = _base_settings(
        ai_database_url=None,
        document_mode="http",
        ai_index_root=tmp_path,
        ai_embedding_model_path=tmp_path / "model.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="BAAI/bge-m3",
        ai_embedding_revision="rev1",
        ai_embedding_variant="fp16",
    )

    class CanonicalDocument:
        async def canonical_artifact(self, _grant, _correlation_id):
            return {
                "schema_version": "idp-canonical-1",
                "pages": [
                    {"page_number": 1, "blocks": [{"type": "Text", "text": "Authorized text."}]}
                ],
            }

    monkeypatch.setattr(RagRuntime, "encoder", lambda _self: _StubEncoder())
    runtime = RagRuntime(settings)
    try:
        result = asyncio.run(
            build_and_publish_version(
                sqlite_db,
                runtime,
                CanonicalDocument(),
                document_id=document_id,
                document_version_id=version_id,
                correlation_id=str(uuid4()),
            )
        )
        assert result == "published"
        with sqlite_db.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, version_id)
            assert row is not None and row.corpus_generation_id is not None
        snapshot = GrantSnapshot(
            class_id=uuid4(),
            school_id=uuid4(),
            grants=(
                ActiveGrant(
                    document_id=document_id,
                    document_version_id=version_id,
                    source_id=str(version_id),
                    index_ref="stale-document-index-ref",
                ),
            ),
        )
        assert list(active_corpora(sqlite_db, runtime, snapshot)) == []
    finally:
        asyncio.run(runtime.close())


def test_index_build_publishes_corpus_and_loads_active_retriever(
    sqlite_db, tmp_path, monkeypatch, caplog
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

    settings = _base_settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
        ai_index_root=tmp_path,
        ai_embedding_model_path=tmp_path / "model.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="BAAI/bge-m3",
        ai_embedding_revision="rev1",
        ai_embedding_variant="fp16",
    )
    stub_encoder = _StubEncoder()
    monkeypatch.setattr(RagRuntime, "encoder", lambda self: stub_encoder)
    caplog.set_level("INFO", logger="app.ai")

    app = create_app(settings)
    with TestClient(app) as client:
        app.state.database = sqlite_db

        class CanonicalDocument:
            async def canonical_artifact(self, _grant, _correlation_id):
                return canonical

        app.state.document = CanonicalDocument()

        result = _build_for_test(
            client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
        )
        assert result == "published"
        assert "ingestion_index_corpus_build_started" in caplog.messages
        assert "ingestion_index_corpus_build_completed" in caplog.messages
        assert "ingestion_index_artifact_published" in caplog.messages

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
            outcome = _build_for_test(
                client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
            )
            assert outcome in {"already_ready", "published"}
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


def test_index_build_emits_safe_artifact_publish_failure_stage(
    sqlite_db, tmp_path, monkeypatch, caplog
):
    document_id, version_id = uuid4(), uuid4()
    settings = _base_settings(
        ai_database_url=None,
        ai_index_root=tmp_path,
        ai_embedding_model_path=tmp_path / "model.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="BAAI/bge-m3",
        ai_embedding_revision="rev1",
        ai_embedding_variant="fp16",
    )
    runtime = RagRuntime(settings)
    monkeypatch.setattr(RagRuntime, "encoder", lambda _self: _StubEncoder())

    def unavailable_storage(_self, _generation_id, _local_path):
        raise AppError(503)

    monkeypatch.setattr(RagRuntime, "publish_index_generation", unavailable_storage)

    class CanonicalDocument:
        async def canonical_artifact(self, _grant, _correlation_id):
            return {
                "schema_version": "idp-canonical-1",
                "pages": [
                    {"page_number": 1, "blocks": [{"type": "Text", "text": "Allowed source text."}]}
                ],
            }

    caplog.set_level("WARNING", logger="app.ai")
    try:
        with pytest.raises(AppError):
            asyncio.run(
                build_and_publish_version(
                    sqlite_db,
                    runtime,
                    CanonicalDocument(),
                    document_id=document_id,
                    document_version_id=version_id,
                    correlation_id=str(uuid4()),
                )
            )
        assert "ingestion_index_artifact_publish_unavailable" in caplog.messages
    finally:
        asyncio.run(runtime.close())


def test_locate_citations_preserves_explicit_fallback_page(service_auth):
    doc_id, ver_id = uuid4(), uuid4()
    class_id, school_id = uuid4(), uuid4()
    grant = ActiveGrant(
        document_id=doc_id,
        document_version_id=ver_id,
        source_id=str(ver_id),
        index_ref="index-v1",
    )
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/v1/rag-scope/validate"
        assert request.method == "POST"
        return httpx.Response(200, json={"valid": True, "invalid_documents": []})

    settings = _base_settings(
        service_auth,
        document_mode="http",
        document_api_url="http://document.test",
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
                "document_name": "Tài liệu lớp học",
                "page": 7,
            }

            # 2) Without a Document locator contract, use the explicit canonical page only.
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
                "document_name": "Tài liệu lớp học",
                "page": 7,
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

    settings = _base_settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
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
        app.state.database = sqlite_db
        class CanonicalDocument:
            async def canonical_artifact(self, _grant, _correlation_id):
                return canonical

        app.state.document = CanonicalDocument()
        assert _build_for_test(
            client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
        ) == "published"
        with sqlite_db.SessionLocal() as session:
            gen_id = session.get(IndexedDocumentVersion, ver_id).corpus_generation_id
        assert gen_id in app.state.runtime._retrievers
        gen_dir = tmp_path / str(gen_id)
        assert chunking_is_current(gen_dir)
        manifest = json.loads((gen_dir / "manifest.json").read_bytes())
        manifest.pop("chunking_version")
        (gen_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        assert not chunking_is_current(gen_dir)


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

    settings = _base_settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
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
        app.state.database = sqlite_db
        class CanonicalDocument:
            async def canonical_artifact(self, _grant, _correlation_id):
                return canonical

        app.state.document = CanonicalDocument()
        snapshot = GrantSnapshot(
            class_id=class_id,
            school_id=school_id,
            grants=(
                ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id)),
            ),
        )

        # Build with encoder A
        assert _build_for_test(
            client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
        ) == "published"
        with sqlite_db.SessionLocal() as session:
            gen_a = session.get(IndexedDocumentVersion, ver_id).corpus_generation_id

        # Switch to encoder B while DB still points to READY generation from encoder A:
        # 1) Calling /index/build must rebuild (NOT return already_ready)!
        active_encoder["value"] = _AltEncoder()
        assert _build_for_test(
            client, sqlite_db, app.state.runtime, app.state.document, doc_id, ver_id
        ) == "published"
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
            assert _build_for_test(
                client, sqlite_db, worker_runtime, app.state.document, doc_id, ver_id
            ) == "published"
            with sqlite_db.SessionLocal() as session:
                rebuilt = session.get(IndexedDocumentVersion, ver_id)
                assert rebuilt.status == IndexStatus.READY
                assert rebuilt.corpus_generation_id not in (gen_a, gen_b)
                assert rebuilt.retry_after is None
        finally:
            client.portal.call(worker_runtime.close)
