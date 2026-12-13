"""Budgeted OpenAI-compatible embedding adapter for versioned RAG indexes."""

from __future__ import annotations

import json
from decimal import ROUND_CEILING, Decimal
from urllib.parse import urlsplit

import httpx
import numpy as np


class ExternalEmbedding:
    """Encode using an explicitly selected endpoint, model, tokenizer and spend gate.

    ``max_request_tokens`` is a provider-enforced upper bound, not an estimate
    derived from text length. Unknown costs stay reserved for reconciliation.
    """

    def __init__(
        self,
        *,
        endpoint,
        api_key,
        model,
        provider,
        dimensions,
        counter,
        max_request_tokens,
        price_per_million,
        budget,
        openrouter_provider=None,
        client=None,
    ):
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError(
                "External embedding requires a credential-free HTTPS endpoint"
            )
        if not all(
            isinstance(v, str) and v.strip() for v in (api_key, model, provider)
        ):
            raise ValueError("Explicit provider identity and credentials required")
        if (
            type(dimensions) is not int
            or dimensions < 1
            or type(max_request_tokens) is not int
            or max_request_tokens < 1
        ):
            raise ValueError("Invalid embedding dimension or request token limit")
        price = Decimal(str(price_per_million))
        if not price.is_finite() or price <= 0 or budget is None:
            raise ValueError(
                "An explicit positive price ceiling and budget gate are required"
            )
        if not callable(getattr(counter, "count", None)) or not isinstance(
            getattr(counter, "identity", None), dict
        ):
            raise TypeError("An identified exact input tokenizer is required")
        self.endpoint, self.api_key, self.model, self.provider = (
            endpoint,
            api_key,
            model,
            provider,
        )
        if url.hostname == "openrouter.ai":
            if (
                openrouter_provider != "openai"
                or model != "openai/text-embedding-3-small"
            ):
                raise ValueError("OpenRouter embeddings must pin the accepted OpenAI model/provider")
        elif openrouter_provider is not None:
            raise ValueError("OpenRouter provider routing requires an OpenRouter endpoint")
        self.openrouter_provider = openrouter_provider
        self.dimensions, self.counter, self.max_request_tokens = (
            dimensions,
            counter,
            max_request_tokens,
        )
        self.price, self.budget = price, budget
        self.client = client or httpx.Client(timeout=30, follow_redirects=False)
        self._owns_client = client is None
        self.identity = {
            "adapter": "openai-compatible-embedding-v1",
            "model": model,
            "endpoint": endpoint,
            "provider": provider,
            "dimension": dimensions,
            "normalization": "l2",
            "tokenizer": dict(counter.identity),
            "passage_prefix": "",
            "query_prefix": "",
        }
        if openrouter_provider is not None:
            self.identity["routing"] = {
                "only": [openrouter_provider],
                "allow_fallbacks": False,
            }

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def encode(
        self,
        texts,
        *,
        role,
        cache_dir=None,
        cache_queries=False,
        batch_size=8,
        progress=None,
    ):
        del cache_dir, cache_queries
        if (
            role not in {"query", "passage"}
            or type(batch_size) is not int
            or not 1 <= batch_size <= 128
        ):
            raise ValueError("Invalid embedding role or batch size")
        if not isinstance(texts, (list, tuple)) or any(
            not isinstance(v, str) or not v.strip() for v in texts
        ):
            raise ValueError("Embedding inputs must be nonempty text")
        counts = [self.counter.count(value) for value in texts]
        if any(type(count) is not int or count < 1 for count in counts):
            raise ValueError("Embedding input token counts are invalid")
        batches = []
        batch, batch_tokens = [], 0
        for value, count in zip(texts, counts, strict=True):
            if count > self.max_request_tokens:
                raise ValueError(
                    "Embedding input exceeds the configured request token limit"
                )
            if batch and (
                len(batch) >= batch_size
                or batch_tokens + count > self.max_request_tokens
            ):
                batches.append(batch)
                batch, batch_tokens = [], 0
            batch.append(value)
            batch_tokens += count
        if batch:
            batches.append(batch)

        vectors = []
        completed = 0
        for batch in batches:
            reservation = self.budget.reserve(
                max_prompt_tokens=self.max_request_tokens,
                max_completion_tokens=0,
                model=self.model,
                provider=self.provider,
                prompt_price_per_million=self.price,
                completion_price_per_million=0,
            )
            try:
                request_body = {
                    "model": self.model,
                    "input": batch,
                    "dimensions": self.dimensions,
                }
                if self.openrouter_provider is not None:
                    request_body["provider"] = {
                        "only": [self.openrouter_provider],
                        "allow_fallbacks": False,
                        "max_price": {"prompt": float(self.price)},
                    }
                with self.client.stream(
                    "POST",
                    self.endpoint,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=request_body,
                ) as response:
                    if response.status_code != 200:
                        self.budget.mark_unknown(
                            reservation, reason=f"embedding_http_{response.status_code}"
                        )
                        raise RuntimeError(
                            "Embedding provider failed; usage requires reconciliation"
                        )
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 16 * 1024 * 1024:
                            self.budget.mark_unknown(
                                reservation, reason="embedding_response_too_large"
                            )
                            raise ValueError("Embedding response exceeds size limit")
            except (httpx.HTTPError, TimeoutError) as exc:
                self.budget.mark_unknown(
                    reservation, reason="embedding_transport_error"
                )
                raise RuntimeError(
                    "Embedding provider unavailable; reservation held"
                ) from exc
            try:
                body = json.loads(raw)
            except (ValueError, TypeError, UnicodeDecodeError) as exc:
                self.budget.mark_unknown(
                    reservation, reason="embedding_response_invalid"
                )
                raise ValueError("Invalid embedding response") from exc
            usage = body.get("usage") if isinstance(body, dict) else None
            tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
            if (
                type(tokens) is not int
                or tokens < 0
                or tokens > self.max_request_tokens
            ):
                self.budget.mark_unknown(reservation, reason="embedding_usage_invalid")
                raise ValueError("Embedding usage unavailable; reservation held")
            cost = (Decimal(tokens) * self.price / 1_000_000).quantize(
                Decimal("0.000000000001"), rounding=ROUND_CEILING
            )
            self.budget.settle(
                reservation,
                {"cost": str(cost), "prompt_tokens": tokens, "completion_tokens": 0},
                provider=self.provider,
            )
            response_model = body.get("model")
            openai_native_alias = (
                self.endpoint.startswith("https://openrouter.ai/")
                and self.openrouter_provider == "openai"
                and self.model == "openai/text-embedding-3-small"
                and response_model == "text-embedding-3-small"
            )
            if response_model != self.model and not openai_native_alias:
                if body.get("model") == self.model.rsplit("/", 1)[-1]:
                    raise ValueError("Embedding response model omitted its provider namespace")
                raise ValueError(
                    "Embedding response model differs from the configured corpus identity"
                )
            data = body.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise ValueError("Embedding response count mismatch")
            if any(
                not isinstance(item, dict) or type(item.get("index")) is not int
                for item in data
            ):
                raise ValueError("Embedding response indexes are invalid")
            indexed = {
                item.get("index"): item.get("embedding")
                for item in data
                if isinstance(item, dict)
            }
            if len(indexed) != len(batch) or set(indexed) != set(range(len(batch))):
                raise ValueError("Embedding response indexes are invalid")
            values = np.asarray(
                [indexed[i] for i in range(len(batch))], dtype=np.float32
            )
            if (
                values.shape != (len(batch), self.dimensions)
                or not np.isfinite(values).all()
            ):
                raise ValueError("Embedding response dimensions or values are invalid")
            norms = np.linalg.norm(values, axis=1, keepdims=True)
            if not np.isfinite(norms).all() or np.any(norms <= 1e-12):
                raise ValueError("Embedding vector has invalid norm")
            vectors.extend(values / norms)
            completed += len(batch)
            if progress:
                progress(completed, len(texts))
        return (
            np.stack(vectors)
            if vectors
            else np.empty((0, self.dimensions), dtype=np.float32),
            {
                "items": len(texts),
                "input_tokens": sum(counts),
                "cache_hits": 0,
            },
        )
