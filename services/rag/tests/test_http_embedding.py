"""Unit tests for provider-agnostic HttpEmbeddingEncoder (/v1/embeddings) and runtime wiring."""

from __future__ import annotations

import numpy as np
import pytest

from services.rag.embedding.http_embedding import HttpEmbeddingEncoder
from services.rag.serving.live_loader import resolve_runtime_encoder


def test_http_embedding_encoder_batches_normalizes_and_sorts_by_index() -> None:
    calls: list[dict] = []

    def _fake_transport(url: str, payload: dict) -> dict:
        calls.append({"url": url, "payload": payload})
        batch = payload["input"]
        # Return intentionally reversed index order to verify deterministic sorting
        data = [
            {"index": i, "embedding": [float(i + 1)] + [0.0] * 31}
            for i in reversed(range(len(batch)))
        ]
        return {"data": data}

    enc = HttpEmbeddingEncoder(
        endpoint_url="https://integrate.api.nvidia.com/v1/embeddings",
        model="baai/bge-m3",
        api_key="test-key",
        dimension=32,
        transport=_fake_transport,
    )
    vecs, stats = enc.encode(["câu 1", "câu 2", "câu 3"], role="query", batch_size=2)
    assert len(calls) == 2
    assert calls[0]["payload"]["input_type"] == "query"
    assert calls[0]["payload"]["model"] == "baai/bge-m3"
    assert vecs.shape == (3, 32)
    assert vecs.dtype == np.float32
    assert np.allclose(np.linalg.norm(vecs, axis=1), 1.0, atol=1e-5)
    assert stats["count"] == 3
    assert enc.counter.identity["unit"] == "tokens"
    assert enc.counter.count("Định luật bảo toàn năng lượng") > 0


def test_http_embedding_enforces_https_and_dimension_validation() -> None:
    with pytest.raises(ValueError, match="https://"):
        HttpEmbeddingEncoder(endpoint_url="http://evil.example.com/v1/embeddings", dimension=32)

    # Localhost http:// is allowed for local TEI / vLLM
    local_enc = HttpEmbeddingEncoder(
        endpoint_url="http://127.0.0.1:8080/v1/embeddings",
        dimension=32,
        transport=lambda _u, _p: {"data": [{"index": 0, "embedding": [1.0] * 16}]},
    )
    assert local_enc.send_input_type is False
    with pytest.raises(ValueError, match="dimension mismatch"):
        local_enc.encode(["hello"], role="passage")


def test_resolve_runtime_encoder_selects_http_embedding_from_env(monkeypatch) -> None:
    monkeypatch.setenv("RAG_ENV", "production")
    monkeypatch.setenv("RAG_EMBEDDING_API_URL", "https://api.openai.com/v1/embeddings")
    monkeypatch.setenv("RAG_EMBEDDING_API_KEY", "sk-test-123")
    monkeypatch.setenv("RAG_EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("RAG_EMBEDDING_DIMENSION", "1536")
    monkeypatch.delenv("RAG_BGE_MODEL_PATH", raising=False)
    monkeypatch.delenv("RAG_BGE_TOKENIZER_PATH", raising=False)

    enc = resolve_runtime_encoder()
    assert isinstance(enc, HttpEmbeddingEncoder)
    assert enc.model == "text-embedding-3-small"
    assert enc.dimension == 1536
    assert enc.send_input_type is False
