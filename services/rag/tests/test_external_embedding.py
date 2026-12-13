import json
from typing import ClassVar

import httpx
import numpy as np
import pytest
from rag.chunking.chunking import CHUNKING_VERSION
from rag.chunking.token_budget import TiktokenCounter
from rag.embedding.external_embedding import ExternalEmbedding
from rag.retrieval.corpus import corpus_is_compatible


class Counter:
    identity: ClassVar = {"kind": "test", "unit": "tokens"}

    def count(self, value):
        return len(value.split())


class Budget:
    def __init__(self):
        self.events = []

    def reserve(self, **kwargs):
        self.events.append(("reserve", kwargs))
        return "r1"

    def settle(self, reservation, usage, *, provider):
        self.events.append(("settle", reservation, usage, provider))

    def mark_unknown(self, reservation, *, reason):
        self.events.append(("unknown", reservation, reason))


def test_cl100k_tokenizer_uses_stable_vocabulary_identity():
    first = TiktokenCounter("cl100k_base")
    second = TiktokenCounter("cl100k_base")
    assert first.count("Hello world") == 2
    assert first.identity == second.identity
    assert first.identity["encoding"] == "cl100k_base"
    assert len(first.identity["sha256"]) == 64


def make_adapter(handler):
    budget = Budget()
    adapter = ExternalEmbedding(
        endpoint="https://example.test/v1/embeddings",
        api_key="testing-key",
        model="fixture-v1",
        provider="fixture",
        dimensions=2,
        counter=Counter(),
        max_request_tokens=20,
        price_per_million="0.02",
        budget=budget,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return adapter, budget


def test_embedding_closes_only_http_client_it_owns():
    owned, _ = make_adapter(lambda _request: httpx.Response(200))
    # The adapter from the helper receives an injected test client and leaves it to its owner.
    injected_client = owned.client
    owned.close()
    assert not injected_client.is_closed
    injected_client.close()

    own_client_adapter = ExternalEmbedding(
        endpoint="https://example.test/v1/embeddings",
        api_key="testing-key",
        model="fixture-v1",
        provider="fixture",
        dimensions=2,
        counter=Counter(),
        max_request_tokens=20,
        price_per_million="0.02",
        budget=Budget(),
    )
    client = own_client_adapter.client
    own_client_adapter.close()
    assert client.is_closed


def test_embedding_reserves_global_budget_and_normalizes_and_maps_indices():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer testing-key"
        return httpx.Response(
            200,
            json={
                "model": "fixture-v1",
                "data": [
                    {"index": 1, "embedding": [0, 5]},
                    {"index": 0, "embedding": [3, 4]},
                ],
                "usage": {"total_tokens": 4},
            },
        )

    adapter, budget = make_adapter(handler)
    vectors, _ = adapter.encode(["first text", "second text"], role="passage")
    np.testing.assert_allclose(vectors, [[0.6, 0.8], [0.0, 1.0]])
    assert budget.events[0][1]["max_prompt_tokens"] == 20
    assert budget.events[1][2]["cost"] == "8.0000E-8"
    assert adapter.identity["normalization"] == "l2"


def test_embedding_batches_respect_item_and_token_limits():
    request_sizes = []

    def handler(request):
        payload = json.loads(request.content)
        request_sizes.append((len(payload["input"]), sum(len(v.split()) for v in payload["input"])))
        return httpx.Response(
            200,
            json={
                "model": "fixture-v1",
                "data": [
                    {"index": index, "embedding": [1, 0]}
                    for index, _ in enumerate(payload["input"])
                ],
                "usage": {"total_tokens": sum(len(v.split()) for v in payload["input"])},
            },
        )

    adapter, _ = make_adapter(handler)
    texts = [" ".join([f"word{index}"] * 6) for index in range(5)]
    vectors, stats = adapter.encode(
        texts,
        role="passage",
        batch_size=4,
    )

    assert request_sizes == [(3, 18), (2, 12)]
    assert vectors.shape == (5, 2)
    assert stats["input_tokens"] == 30


def test_embedding_rejects_single_input_over_token_limit_before_reserving():
    adapter, budget = make_adapter(lambda _request: httpx.Response(500))

    with pytest.raises(ValueError, match="configured request token limit"):
        adapter.encode([" ".join(["word"] * 21)], role="passage")

    assert budget.events == []


def test_openrouter_embedding_pins_one_provider_without_fallback():
    def handler(request):
        payload = json.loads(request.content)
        assert payload["model"] == "openai/text-embedding-3-small"
        assert payload["provider"] == {
            "only": ["openai"],
            "allow_fallbacks": False,
            "max_price": {"prompt": 0.02},
        }
        return httpx.Response(
            200,
            json={
                "model": "openai/text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1, 0]}],
                "usage": {"total_tokens": 1},
            },
        )

    adapter = ExternalEmbedding(
        endpoint="https://openrouter.ai/api/v1/embeddings",
        api_key="testing-key",
        model="openai/text-embedding-3-small",
        provider="openrouter",
        openrouter_provider="openai",
        dimensions=2,
        counter=Counter(),
        max_request_tokens=20,
        price_per_million="0.02",
        budget=Budget(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    vectors, _ = adapter.encode(["hello"], role="passage")
    np.testing.assert_allclose(vectors, [[1, 0]])
    assert adapter.identity["routing"] == {"only": ["openai"], "allow_fallbacks": False}


def test_openrouter_accepts_only_the_pinned_openai_native_embedding_alias():
    def handler(request):
        payload = json.loads(request.content)
        assert payload["model"] == "openai/text-embedding-3-small"
        assert payload["provider"] == {
            "only": ["openai"],
            "allow_fallbacks": False,
            "max_price": {"prompt": 0.02},
        }
        return httpx.Response(
            200,
            json={
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1, 0]}],
                "usage": {"total_tokens": 1},
            },
        )

    adapter = ExternalEmbedding(
        endpoint="https://openrouter.ai/api/v1/embeddings",
        api_key="testing-key",
        model="openai/text-embedding-3-small",
        provider="openrouter",
        openrouter_provider="openai",
        dimensions=2,
        counter=Counter(),
        max_request_tokens=20,
        price_per_million="0.02",
        budget=Budget(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    vectors, _ = adapter.encode(["hello"], role="passage")

    np.testing.assert_allclose(vectors, [[1, 0]])
    assert adapter.identity["model"] == "openai/text-embedding-3-small"
    assert adapter.identity["routing"] == {"only": ["openai"], "allow_fallbacks": False}


def test_unknown_usage_and_timeout_keep_reservation():
    adapter, budget = make_adapter(
        lambda request: httpx.Response(200, json={"data": []})
    )
    with pytest.raises(ValueError, match="usage"):
        adapter.encode(["x"], role="query")
    assert budget.events[-1][0] == "unknown"

    def timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)

    adapter, budget = make_adapter(timeout)
    with pytest.raises(RuntimeError, match="reservation held"):
        adapter.encode(["x"], role="query")
    assert budget.events[-1][0] == "unknown"


def test_wrong_dimension_is_rejected_after_settling_usage():
    adapter, budget = make_adapter(
        lambda request: httpx.Response(
            200,
            json={
                "model": "fixture-v1",
                "data": [{"index": 0, "embedding": [1, 2, 3]}],
                "usage": {"total_tokens": 1},
            },
        )
    )
    with pytest.raises(ValueError, match="dimensions"):
        adapter.encode(["x"], role="query")
    assert budget.events[-1][0] == "settle"


def test_unqualified_embedding_model_response_is_rejected():
    adapter, _ = make_adapter(
        lambda _request: httpx.Response(
            200,
            json={
                "model": "fixture-v1",
                "data": [{"index": 0, "embedding": [1, 0]}],
                "usage": {"total_tokens": 1},
            },
        )
    )
    adapter.model = "provider/fixture-v1"

    with pytest.raises(ValueError, match="omitted its provider namespace"):
        adapter.encode(["x"], role="query")


def test_endpoint_query_is_rejected_to_keep_identity_free_of_credentials():
    with pytest.raises(ValueError, match="credential-free HTTPS"):
        ExternalEmbedding(
            endpoint="https://example.test/embeddings?key=secret",
            api_key="x",
            model="m",
            provider="p",
            dimensions=2,
            counter=Counter(),
            max_request_tokens=10,
            price_per_million="0.02",
            budget=Budget(),
        )


def test_corpus_rejects_changed_external_provider_model_and_dimension(tmp_path):
    adapter, _ = make_adapter(lambda request: httpx.Response(500))
    (tmp_path / "embeddings").mkdir()
    (tmp_path / "manifest.json").write_text(json.dumps({"chunking_version": CHUNKING_VERSION}))
    (tmp_path / "embeddings" / "profile.json").write_text(json.dumps({"encoder": adapter.identity}))
    assert corpus_is_compatible(tmp_path, encoder=adapter)
    for field, changed in (("provider", "other"), ("model", "other-v1"), ("dimension", 3)):
        prior = adapter.identity[field]
        adapter.identity[field] = changed
        assert not corpus_is_compatible(tmp_path, encoder=adapter)
        adapter.identity[field] = prior
