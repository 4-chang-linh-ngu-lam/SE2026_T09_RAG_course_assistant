import json

import httpx
import numpy as np
import pytest
from rag.search.external_reranker import ExternalReranker


class Budget:
    def __init__(self):
        self.events = []

    def reserve(self, **values):
        self.events.append(("reserve", values))
        return "r"

    def settle(self, reservation, usage, *, provider):
        self.events.append(("settle", reservation, usage, provider))

    def mark_unknown(self, reservation, *, reason):
        self.events.append(("unknown", reservation, reason))


def build(handler):
    budget = Budget()
    adapter = ExternalReranker(
        endpoint="https://example.test/rerank",
        api_key="key",
        model="test-v1",
        provider="test",
        max_request_tokens=100,
        max_documents=10,
        price_per_million="0.02",
        budget=budget,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return adapter, budget


def test_rerank_maps_original_order_and_settles_shared_budget():
    adapter, budget = build(
        lambda request: httpx.Response(
            200,
            json={
                "model": "test-v1",
                "usage": {"total_tokens": 20},
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.2},
                ],
            },
        )
    )
    scores, _ = adapter.score("question", ["first", "second"])
    np.testing.assert_allclose(scores, [0.2, 0.9])
    assert budget.events[0][1]["max_prompt_tokens"] == 100
    assert budget.events[-1][0] == "settle"


def test_openrouter_reranker_pins_cohere_without_provider_fallback():
    def handler(request):
        payload = json.loads(request.content)
        assert payload["model"] == "cohere/rerank-5-fast"
        assert payload["top_n"] == 2
        assert "max_tokens" not in payload
        assert payload["provider"] == {
            "only": ["cohere"],
            "allow_fallbacks": False,
            "max_price": {"prompt": 0.02},
        }
        return httpx.Response(
            200,
            json={
                "model": "cohere/rerank-5-fast",
                "usage": {"total_tokens": 5},
                "results": [
                    {"index": 0, "relevance_score": 0.8},
                    {"index": 1, "relevance_score": 0.2},
                ],
            },
        )

    budget = Budget()
    adapter = ExternalReranker(
        endpoint="https://openrouter.ai/api/v1/rerank",
        api_key="key",
        model="cohere/rerank-5-fast",
        provider="openrouter",
        openrouter_provider="cohere",
        max_request_tokens=100,
        max_documents=10,
        price_per_million="0.02",
        budget=budget,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    scores, _ = adapter.score("question", ["first", "second"])
    np.testing.assert_allclose(scores, [0.8, 0.2])
    assert adapter.identity["routing"] == {"only": ["cohere"], "allow_fallbacks": False}


def test_openrouter_reranker_rejects_input_larger_than_reserved_token_ceiling():
    adapter = ExternalReranker(
        endpoint="https://openrouter.ai/api/v1/rerank",
        api_key="key",
        model="cohere/rerank-5-fast",
        provider="openrouter",
        openrouter_provider="cohere",
        max_request_tokens=100,
        max_documents=10,
        price_per_million="0.02",
        budget=Budget(),
        client=httpx.Client(transport=httpx.MockTransport(
            lambda _request: pytest.fail("oversized request was sent")
        )),
    )
    with pytest.raises(ValueError, match="too large"):
        adapter.score("q" * 51, ["d" * 50])


def test_rerank_timeout_and_missing_usage_hold_reservation():
    def timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)

    adapter, budget = build(timeout)
    with pytest.raises(RuntimeError, match="reservation held"):
        adapter.score("question", ["first"])
    assert budget.events[-1][0] == "unknown"
    adapter, budget = build(lambda request: httpx.Response(200, json={"results": []}))
    with pytest.raises(ValueError, match="usage"):
        adapter.score("question", ["first"])
    assert budget.events[-1][0] == "unknown"


def test_rerank_duplicate_indices_rejected_after_settlement():
    adapter, budget = build(
        lambda request: httpx.Response(
            200,
            json={
                "model": "test-v1",
                "usage": {"total_tokens": 20},
                "results": [
                    {"index": 0, "relevance_score": 0.1},
                    {"index": 0, "relevance_score": 0.2},
                ],
            },
        )
    )
    with pytest.raises(ValueError, match="indexes"):
        adapter.score("question", ["first", "second"])
    assert budget.events[-1][0] == "settle"
