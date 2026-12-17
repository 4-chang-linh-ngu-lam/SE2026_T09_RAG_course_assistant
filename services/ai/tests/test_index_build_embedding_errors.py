"""An embedding provider fault is retried; a bad source is not.

`build_and_publish_version` maps every ValueError to INDEX_BUILD_INVALID (never
retried). Provider payload faults used to be ValueErrors too, so one short or
NaN batch from the API made a document version permanently unindexable.
"""
from __future__ import annotations

import asyncio
from uuid import uuid4

import numpy as np
import pytest
from rag.embedding.http_embedding import EmbeddingResponseError

import app.modules.indexing.builder as builder_mod
from app.config import Settings
from app.modules.indexing.builder import retry_next_index
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.indexing.service import request_build
from app.runtime.rag_runtime import RagRuntime


class _StubEncoder:
    class _Counter:
        identity = {"kind": "test_words", "unit": "tokens", "version": 1}

        def count(self, text):
            return max(1, len(text.split()))

    counter = _Counter()
    identity = {"adapter": "test-stub-bge", "dimension": 4, "passage_prefix": ""}

    def encode(self, texts, **_kwargs):
        vectors = np.ones((len(texts), 4), dtype=np.float32)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True), {"items": len(texts)}


class _Document:
    async def canonical_artifact(self, _grant, _correlation):
        return {
            "schema_version": "idp-canonical-1",
            "pages": [{"page_number": 1, "blocks": [{"type": "Text", "text": "Nội dung hợp lệ."}]}],
        }


@pytest.mark.parametrize(
    ("error", "code", "still_queued"),
    [
        (EmbeddingResponseError("embedding API returned mismatched batch size"), "INDEX_BUILD_FAILED", True),
        (ValueError("chunking validation failed"), "INDEX_BUILD_INVALID", False),
    ],
)
def test_embedding_payload_fault_is_retried_but_bad_source_is_not(
    sqlite_db, tmp_path, monkeypatch, error, code, still_queued
):
    version = uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, version, document_id=uuid4(), canonical_sha256="d" * 64)
    runtime = RagRuntime(
        Settings(
            ai_environment="local_dev",
            ai_index_root=tmp_path,
            document_mode="http",
            ai_embedding_mode="http",
            ai_embedding_api_url="https://embed.example.com/v1/embeddings",
            ai_embedding_model="baai/bge-m3",
        )
    )
    runtime.encoder = lambda: _StubEncoder()  # type: ignore[method-assign]
    seen_formats = []

    def failing_build(documents, *_args, **_kwargs):
        seen_formats.extend(d.format for d in documents)
        raise error

    monkeypatch.setattr(builder_mod, "build_corpus", failing_build)
    try:
        asyncio.run(retry_next_index(sqlite_db, runtime, _Document(), "corr"))  # type: ignore[arg-type]
    finally:
        asyncio.run(runtime.close())
    # Canonical projection output is chunked with the projection's heading rules.
    assert seen_formats == ["canonical"]
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, version)
        assert row.error_code == code
        assert (row.build_requested_at is not None) is still_queued
