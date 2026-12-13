"""Tests for HttpCrossEncoderReranker, OpenAICompatibleGenerator breaker, and SSRF guards."""

from __future__ import annotations

import io
import json
import time
import urllib.error

import numpy as np
import pytest

from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.search.http_reranking import HttpCrossEncoderReranker
from rag.search.text_reranking import PairBudgetError
from rag.serving.circuit_breaker import CircuitOpenError, ServingCircuitBreaker


def test_http_reranker_no_llm_fallback_ssrf_and_auto_batching(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "llm-secret-do-not-use")
    monkeypatch.setenv("NVIDIA_API_KEY", "nv-secret-do-not-use")

    with pytest.raises(ValueError, match="https://"):
        HttpCrossEncoderReranker(url="http://api.jina.ai/v1/rerank")
    with pytest.raises(ValueError, match="blocked"):
        HttpCrossEncoderReranker(url="http://169.254.169.254/v1/rerank")

    seen_nim: list[dict] = []

    def nim_transport(_url: str, payload: dict) -> dict:
        seen_nim.append(payload)
        passages = payload["passages"]
        # Return reverse-indexed logits without truncation field.
        return {
            "rankings": [
                {"index": i, "logit": float(len(passages) - i) * 0.5}
                for i in range(len(passages) - 1, -1, -1)
            ]
        }

    reranker_nim = HttpCrossEncoderReranker(
        url="https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking",
        api_format="nim",
        max_pairs=2,
        max_tokens=128,
        transport=nim_transport,
    )
    assert reranker_nim._api_key is None
    docs = ["đoạn 1", "đoạn 2", "đoạn 3", "đoạn 4", "đoạn 5"]
    scores, stats = reranker_nim.score("câu hỏi toán", docs)
    assert scores.dtype == np.float32
    assert len(scores) == 5
    assert stats["batches"] == 3
    assert [len(call["passages"]) for call in seen_nim] == [2, 2, 1]
    assert all("truncate" not in call for call in seen_nim)

    # Standard Jina/TEI/vLLM format on single-label Docker hostname over HTTP.
    seen_std: list[dict] = []

    def std_transport(_url: str, payload: dict) -> dict:
        seen_std.append(payload)
        return {
            "results": [
                {"index": i, "relevance_score": 0.1 * (i + 1)}
                for i in range(len(payload["documents"]))
            ]
        }

    reranker_std = HttpCrossEncoderReranker(
        url="http://tei-rerank:80/v1/rerank",
        api_key="rerank-explicit-key",
        api_format="standard",
        max_pairs=4,
        transport=std_transport,
    )
    assert reranker_std._api_key == "rerank-explicit-key"
    std_scores, _ = reranker_std.score("quang hợp", ["a", "b"])
    assert np.allclose(std_scores, [0.1, 0.2])
    assert seen_std[0]["return_documents"] is False


def test_http_reranker_pair_budget_deadline_and_circuit_breaker():
    calls = {"n": 0}

    def slow_transport(_url: str, payload: dict) -> dict:
        calls["n"] += 1
        time.sleep(0.05)
        return {
            "rankings": [{"index": i, "logit": 1.0} for i in range(len(payload["passages"]))]
        }

    reranker = HttpCrossEncoderReranker(
        url="http://localhost:8080/rerank",
        max_pairs=1,
        max_tokens=32,
        transport=slow_transport,
    )
    # Oversized text overflow raises PairBudgetError rather than truncating silently.
    oversized = "từ " * 80
    assert reranker.fits_pair_budget("câu hỏi", oversized) is False
    with pytest.raises(PairBudgetError):
        reranker.score("câu hỏi", [oversized])

    # Deadline exceeded before second batch stops execution cleanly.
    with pytest.raises(TimeoutError):
        reranker.score("câu hỏi", ["ngắn 1", "ngắn 2", "ngắn 3"], deadline=time.monotonic() + 0.03)
    assert calls["n"] < 3

    # Breaker: 409 ignored, 503 x2 opens circuit -> 3rd raises CircuitOpenError without calling transport.
    now = [50.0]
    breaker = ServingCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now[0])
    transport_hits = {"n": 0}
    mode = {"code": 409}

    def err_transport(url: str, _payload: dict) -> dict:
        transport_hits["n"] += 1
        raise urllib.error.HTTPError(url, mode["code"], "Err", {}, io.BytesIO(b""))

    brk_reranker = HttpCrossEncoderReranker(
        url="http://localhost:8080/rerank",
        circuit_breaker=breaker,
        transport=err_transport,
    )
    with pytest.raises(RuntimeError, match="409"):
        brk_reranker.score("q", ["d"])
    assert breaker.state == "closed"
    assert breaker.failure_count == 0

    mode["code"] = 503
    for _ in range(2):
        with pytest.raises(RuntimeError, match="503"):
            brk_reranker.score("q", ["d"])
    assert breaker.state == "open"
    hits_before_open = transport_hits["n"]
    with pytest.raises(CircuitOpenError):
        brk_reranker.score("q", ["d"])
    assert transport_hits["n"] == hits_before_open


def test_openai_compatible_generator_circuit_breaker_ignores_schema_errors():
    now = [100.0]
    breaker = ServingCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=20.0, clock=lambda: now[0])
    gen = OpenAICompatibleGenerator(
        "https://api.example.com/v1",
        "test-gen-key",
        model="deepseek-chat",
        circuit_breaker=breaker,
    )
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    msgs = [{"role": "user", "content": "1+1?"}]

    class _FakeResp:
        def __init__(self, body: dict):
            self._raw = json.dumps(body).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit: int = -1) -> bytes:
            return self._raw

    opener_calls = {"n": 0}
    behavior = {"kind": "bad_schema"}

    class _FakeOpener:
        def open(self, _req, timeout=None):
            del timeout
            opener_calls["n"] += 1
            if behavior["kind"] == "bad_schema":
                return _FakeResp({"choices": []})
            raise TimeoutError("timed out")

    gen.opener = _FakeOpener()

    # Schema error on HTTP 200 must NOT trip circuit breaker.
    with pytest.raises(ValueError, match="missing choices"):
        gen.generate(msgs, schema)
    assert breaker.state == "closed"
    assert breaker.failure_count == 0

    # Two transport timeouts open the circuit; 3rd call raises CircuitOpenError without HTTP call.
    behavior["kind"] = "timeout"
    for _ in range(2):
        with pytest.raises(TimeoutError):
            gen.generate(msgs, schema)
    assert breaker.state == "open"
    calls_at_open = opener_calls["n"]
    with pytest.raises(CircuitOpenError):
        gen.generate(msgs, schema)
    assert opener_calls["n"] == calls_at_open
