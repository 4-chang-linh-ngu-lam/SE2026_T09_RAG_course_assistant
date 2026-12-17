"""Tests for HTTP /v1/embeddings adapter, SSRF guards, redirects, cache, and breaker."""

from __future__ import annotations

import io
import json
import time
import urllib.error

import numpy as np
import pytest

from rag.embedding.contracts import CANARY_TEXTS
from rag.embedding.http_embedding import (
    EmbeddingDeadlineExceeded,
    HttpEmbeddingEncoder,
    _NoRedirect,
    _validate_endpoint_url,
    embedding_deadline,
)
from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible
from rag.serving.circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)


def _deterministic_vec(text: str, dim: int = 32) -> list[float]:
    seed = sum(ord(ch) * (idx + 1) for idx, ch in enumerate(text))
    return [float(((seed + i * 17) % 97) + 1) for i in range(dim)]


def test_validate_endpoint_url_ssrf_rules():
    assert (
        _validate_endpoint_url("https://integrate.api.nvidia.com/v1/embeddings")
        == "https://integrate.api.nvidia.com/v1/embeddings"
    )
    assert (
        _validate_endpoint_url("http://localhost:8080/v1/embeddings")
        == "http://localhost:8080/v1/embeddings"
    )
    assert (
        _validate_endpoint_url("http://127.0.0.1:8080/v1/embeddings")
        == "http://127.0.0.1:8080/v1/embeddings"
    )
    assert (
        _validate_endpoint_url("http://tei-embed:80/v1/embeddings")
        == "http://tei-embed:80/v1/embeddings"
    )

    for bad_url in (
        "http://api.openai.com/v1/embeddings",
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/v1/embeddings",
        "http://metadata/v1/embeddings",
        "https://user:pass@integrate.api.nvidia.com/v1/embeddings",
        "ftp://localhost/v1/embeddings",
        "",
    ):
        with pytest.raises(ValueError):
            _validate_endpoint_url(bad_url)


def test_no_redirect_refuses_redirects():
    handler = _NoRedirect()
    req = type("Req", (), {"full_url": "https://integrate.api.nvidia.com/v1/embeddings"})()
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        handler.redirect_request(
            req, io.BytesIO(b""), 302, "Found", {}, "http://169.254.169.254/"
        )
    assert exc_info.value.code == 302


def test_circuit_breaker_status_classification_and_half_open_probe():
    for non_breaker in (400, 401, 403, 404, 409, 422):
        assert is_breaker_failure_status(non_breaker) is False
    for breaker_status in (429, 500, 502, 503, 504):
        assert is_breaker_failure_status(breaker_status) is True

    now = [100.0]
    breaker = ServingCircuitBreaker(
        failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now[0]
    )
    assert breaker.state == "closed"

    # Non-breaker 409 does not trip the circuit breaker.
    def conflict_transport(_url, _payload):
        raise urllib.error.HTTPError(_url, 409, "Conflict", {}, io.BytesIO(b""))

    enc = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings",
        dimension=32,
        max_retries=0,
        circuit_breaker=breaker,
        transport=conflict_transport,
    )
    with pytest.raises(RuntimeError, match="409"):
        enc.encode(["hello"], role="query", batch_size=1)
    assert breaker.state == "closed"
    assert breaker.failure_count == 0

    # Two 503 failures trip the circuit open.
    calls = {"count": 0}

    def fail_then_recover(url, payload):
        calls["count"] += 1
        if calls["count"] <= 2:
            raise urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b""))
        return {
            "data": [
                {"index": i, "embedding": _deterministic_vec(t, 32)}
                for i, t in enumerate(payload["input"])
            ]
        }

    enc2 = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings",
        dimension=32,
        max_retries=0,
        circuit_breaker=breaker,
        transport=fail_then_recover,
    )
    for _ in range(2):
        with pytest.raises(RuntimeError, match="503"):
            enc2.encode(["alpha"], role="query", batch_size=1)
    assert breaker.state == "open"

    # Open circuit rejects immediately without invoking transport.
    with pytest.raises(CircuitOpenError):
        enc2.encode(["alpha"], role="query", batch_size=1)
    assert calls["count"] == 2

    # Advance past recovery timeout -> single half-open probe slides window on entry.
    now[0] += 11.0
    assert breaker.state == "half_open"
    breaker.before_call()
    # Second concurrent call fails fast while probe is in flight.
    with pytest.raises(CircuitOpenError):
        breaker.before_call()

    breaker.record_success()
    assert breaker.state == "closed"
    vecs, _ = enc2.encode(["alpha"], role="query", batch_size=1)
    assert vecs.shape == (1, 32)


def test_http_encoder_normalization_cache_canary_and_corpus_compat(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LLM_API_KEY", "llm-secret-must-not-leak")
    recorded_payloads: list[dict] = []

    def fake_transport(_url: str, payload: dict) -> dict:
        recorded_payloads.append(payload)
        items = list(enumerate(payload["input"]))
        # Return reversed OpenAI indices to verify sorting by index.
        reversed_items = [
            {"index": idx, "embedding": _deterministic_vec(txt, 32)}
            for idx, txt in reversed(items)
        ]
        return {"data": reversed_items}

    nim_enc = HttpEmbeddingEncoder(
        endpoint_url="https://integrate.api.nvidia.com/v1/embeddings",
        model="baai/bge-m3",
        dimension=32,
        transport=fake_transport,
    )
    assert nim_enc.api_key is None
    assert nim_enc.send_input_type is True

    local_enc = HttpEmbeddingEncoder(
        endpoint_url="http://tei-embed:80/v1/embeddings",
        model="baai/bge-m3",
        dimension=32,
        transport=fake_transport,
    )
    assert local_enc.send_input_type is False

    cache_dir = tmp_path / "emb_cache"
    vecs1, stats1 = nim_enc.encode(
        ["Hàm số bậc hai", "Đạo hàm cơ bản", "Hàm số bậc hai"],
        role="passage",
        cache_dir=cache_dir,
        batch_size=4,
    )
    assert vecs1.dtype == np.float32
    assert vecs1.shape == (3, 32)
    assert np.allclose(np.linalg.norm(vecs1, axis=1), 1.0, atol=1e-5)
    assert np.allclose(vecs1[0], vecs1[2])
    assert stats1["cache_hits"] == 0
    assert recorded_payloads[0]["input_type"] == "passage"
    assert len(recorded_payloads[0]["input"]) == 2

    # Repeat encode hits disk cache with zero additional transport calls.
    before_calls = len(recorded_payloads)
    vecs2, stats2 = nim_enc.encode(
        ["Hàm số bậc hai", "Đạo hàm cơ bản"],
        role="passage",
        cache_dir=cache_dir,
        batch_size=4,
    )
    assert len(recorded_payloads) == before_calls
    assert stats2["cache_hits"] == 2
    assert np.allclose(vecs2, vecs1[:2])

    canaries = nim_enc.canary_vectors()
    assert len(canaries) == len(CANARY_TEXTS)
    assert len(recorded_payloads[-1]["input"]) == len(CANARY_TEXTS)
    assert recorded_payloads[-1]["input_type"] == "query"

    # End-to-end build_corpus + corpus_is_compatible verification.
    corpus_dir = tmp_path / "corpus"
    text = "# Chương 1\n\nNội dung bài học về hàm số và giới hạn trong toán học phổ thông."
    build_corpus(
        [TextDocument(source_id="doc-http-1", text=text, format="markdown")],
        corpus_dir,
        encoder=nim_enc,
        max_tokens=64,
        batch_size=4,
        source_projection=PROJECTION_VERSION,
        embedding_cache_dir=cache_dir,
    )
    manifest = json.loads((corpus_dir / "manifest.json").read_text("utf-8"))
    assert manifest["projection_version"] == PROJECTION_VERSION
    assert corpus_is_compatible(
        corpus_dir, encoder=nim_enc, projection_version=PROJECTION_VERSION
    )


def _vec_response(payload):
    return {
        "data": [
            {"index": i, "embedding": _deterministic_vec(t, 32)}
            for i, t in enumerate(payload["input"])
        ]
    }


def test_breaker_counts_one_outcome_per_request_and_auth_errors_as_failures(monkeypatch):
    monkeypatch.setattr("rag.embedding.http_embedding.time.sleep", lambda _s: None)
    breaker = ServingCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=10.0)
    attempts = {"n": 0}

    def flaky(url, payload):
        attempts["n"] += 1
        if attempts["n"] % 3:  # two 503s, then success, per request
            raise urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b""))
        return _vec_response(payload)

    enc = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings",
        dimension=32,
        max_retries=2,
        circuit_breaker=breaker,
        transport=flaky,
    )
    # Retries that end in success never trip the breaker (they used to count each 503).
    for text in ("a", "b", "c"):
        enc.encode([text], role="query", batch_size=1)
    assert breaker.state == "closed" and breaker.failure_count == 0

    def unauthorized(url, payload):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO(b""))

    bad_key = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings",
        dimension=32,
        max_retries=2,
        circuit_breaker=breaker,
        transport=unauthorized,
    )
    for text in ("x", "y"):
        with pytest.raises(RuntimeError, match="401"):
            bad_key.encode([text], role="query", batch_size=1)
    assert breaker.state == "open"


def test_moving_the_embedding_endpoint_keeps_corpora_compatible(tmp_path):
    def transport(_url, payload):
        return _vec_response(payload)

    first = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings", dimension=32, transport=transport
    )
    moved = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:9090/v1/embeddings", dimension=32, transport=transport
    )
    build_corpus(
        [TextDocument(source_id="s", text="# H\n\nhello world", format="markdown")],
        tmp_path / "c",
        encoder=first,
        max_tokens=32,
        source_projection=PROJECTION_VERSION,
    )
    assert corpus_is_compatible(tmp_path / "c", encoder=moved, projection_version=PROJECTION_VERSION)


def _timing_out_encoder(**kwargs):
    enc = HttpEmbeddingEncoder(
        endpoint_url="http://localhost:8080/v1/embeddings",
        dimension=32,
        timeout_s=30.0,
        max_retries=3,
        **kwargs,
    )
    seen: list[float] = []

    def slow_send(payload, timeout_s=None):
        seen.append(timeout_s)
        time.sleep(min(timeout_s, 0.2))
        raise TimeoutError("timed out")

    enc._send_once = slow_send
    return enc, seen


def test_embedding_deadline_caps_attempt_timeouts_and_retries():
    enc, seen = _timing_out_encoder()
    started = time.monotonic()
    with embedding_deadline(started + 0.5):
        with pytest.raises(TimeoutError):
            enc._post_json({"input": ["q"]})
    elapsed = time.monotonic() - started
    assert elapsed < 1.5  # was 4 attempts x 30 s plus backoff before the deadline applied
    # Float error: (now + 0.5) - now can exceed 0.5 when a coarse clock
    # (Windows: 15.6 ms) has not ticked.
    assert seen and all(t <= 0.5 + 1e-6 for t in seen)
    assert enc.circuit_breaker.failure_count == 0  # caller budget, not a backend failure


def test_embedding_deadline_already_passed_sends_nothing():
    enc, seen = _timing_out_encoder()
    with embedding_deadline(time.monotonic() - 1):
        with pytest.raises(EmbeddingDeadlineExceeded):
            enc._post_json({"input": ["q"]})
    assert seen == []


def test_embedding_deadline_nested_keeps_earliest_and_resets():
    enc, seen = _timing_out_encoder(circuit_breaker=ServingCircuitBreaker(failure_threshold=99))
    now = time.monotonic()
    with embedding_deadline(now + 0.3):
        with embedding_deadline(now + 60):
            with pytest.raises(TimeoutError):
                enc._post_json({"input": ["q"]})
    assert all(t <= 0.3 + 1e-6 for t in seen)
    seen.clear()
    enc.max_retries = 0
    with pytest.raises(RuntimeError):
        enc._post_json({"input": ["q"]})
    assert seen == [30.0]  # outside any block the configured timeout applies again
