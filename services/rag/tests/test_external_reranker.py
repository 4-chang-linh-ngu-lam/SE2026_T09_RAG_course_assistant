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
