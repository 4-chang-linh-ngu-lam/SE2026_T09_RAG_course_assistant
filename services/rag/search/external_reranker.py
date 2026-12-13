"""Budgeted HTTP reranker for providers that return token usage and indexed scores."""

from __future__ import annotations

import json
import re
from decimal import ROUND_CEILING, Decimal
from urllib.parse import urlsplit

import httpx
import numpy as np


class ExternalReranker:
    def __init__(
        self,
        *,
        endpoint,
        api_key,
        model,
        provider,
        max_request_tokens,
        max_documents,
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
            raise ValueError("Reranker requires a credential-free HTTPS endpoint")
        if not all(
            isinstance(v, str) and v.strip() for v in (api_key, model, provider)
        ):
            raise ValueError(
                "Explicit reranker credentials, model and provider are required"
            )
        if (
            type(max_request_tokens) is not int
            or max_request_tokens < 1
            or type(max_documents) is not int
            or not 1 <= max_documents <= 1000
        ):
            raise ValueError("Invalid reranker request limits")
        price = Decimal(str(price_per_million))
        if not price.is_finite() or price <= 0 or budget is None:
            raise ValueError("A positive price ceiling and shared budget are required")
        self.endpoint, self.api_key, self.model, self.provider = (
            endpoint,
            api_key,
            model,
            provider,
        )
        if url.hostname == "openrouter.ai":
            if (
                openrouter_provider != "cohere"
                or model != "cohere/rerank-5-fast"
            ):
                raise ValueError("OpenRouter reranking must pin the accepted Cohere model/provider")
        elif openrouter_provider is not None:
            raise ValueError("OpenRouter provider routing requires an OpenRouter endpoint")
        self.openrouter_provider = openrouter_provider
        self.max_request_tokens, self.max_documents = max_request_tokens, max_documents
        self.price, self.budget = price, budget
        self.client = client or httpx.Client(timeout=30, follow_redirects=False)
        self._owns_client = client is None
        self.identity = {
            "adapter": "indexed-token-reranker-v1",
            "endpoint": endpoint,
            "model": model,
            "provider": provider,
            "max_request_tokens": max_request_tokens,
        }
        if openrouter_provider is not None:
            self.identity["routing"] = {
                "only": [openrouter_provider],
                "allow_fallbacks": False,
            }

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def score(self, query, texts, *, batch_size=8):
        del batch_size
        if (
            not isinstance(query, str)
            or not query.strip()
            or not isinstance(texts, (list, tuple))
        ):
            raise ValueError("Reranker requires a query and candidate list")
        if len(texts) > self.max_documents or any(
            not isinstance(x, str) or not x.strip() for x in texts
        ):
            raise ValueError("Invalid reranker candidates")
        if not texts:
            return np.empty(0, dtype=np.float32), {"items": 0}
        # Each billed token contains at least one UTF-8 byte. This strict upper
        # bound keeps reserved usage from understating a request without using
        # an unapproved local reranker tokenizer.
        max_input_bytes = self.max_request_tokens if self.openrouter_provider else 2_000_000
        if sum(len(value.encode("utf-8")) for value in (query, *texts)) > max_input_bytes:
            raise ValueError("Reranker request is too large")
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
                "query": query,
                "documents": list(texts),
            }
            if self.openrouter_provider is not None:
                request_body.update(
                    top_n=len(texts),
                    provider={
                        "only": [self.openrouter_provider],
                        "allow_fallbacks": False,
                        "max_price": {"prompt": float(self.price)},
                    },
                )
            else:
                request_body["max_tokens"] = self.max_request_tokens
            with self.client.stream(
                "POST",
                self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=request_body,
            ) as response:
                if response.status_code != 200:
                    self.budget.mark_unknown(
                        reservation, reason=f"rerank_http_{response.status_code}"
                    )
                    raise RuntimeError("Reranker failed; usage requires reconciliation")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 2_000_000:
                        self.budget.mark_unknown(
                            reservation, reason="rerank_response_too_large"
                        )
                        raise ValueError("Reranker response is too large")
        except (httpx.HTTPError, TimeoutError) as exc:
            self.budget.mark_unknown(reservation, reason="rerank_transport_error")
            raise RuntimeError("Reranker unavailable; reservation held") from exc
        try:
            body = json.loads(raw)
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            self.budget.mark_unknown(reservation, reason="rerank_response_invalid")
            raise ValueError("Reranker returned invalid JSON") from exc
        usage = body.get("usage") if isinstance(body, dict) else None
        tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(tokens) is not int or tokens < 0 or tokens > self.max_request_tokens:
            self.budget.mark_unknown(reservation, reason="rerank_usage_invalid")
            raise ValueError("Reranker usage unavailable; reservation held")
        cost = (Decimal(tokens) * self.price / 1_000_000).quantize(
            Decimal("0.000000000001"), rounding=ROUND_CEILING
        )
        self.budget.settle(
            reservation,
            {"cost": str(cost), "prompt_tokens": tokens, "completion_tokens": 0},
            provider=self.provider,
        )
        response_model = body.get("model")
        versioned_openrouter_alias = (
            self.openrouter_provider is not None
            and re.fullmatch(re.escape(self.model) + r"-\d{8}", str(response_model)) is not None
        )
        cohere_native_alias = (
            self.endpoint.startswith("https://openrouter.ai/")
            and self.model == "cohere/rerank-5-fast"
            and response_model == "rerank-v5.0-fast"
        )
        if response_model != self.model and not versioned_openrouter_alias and not cohere_native_alias:
            safe_model = response_model[:128] if isinstance(response_model, str) else "invalid"
            raise ValueError(
                f"Reranker response model differs from configured model: {safe_model}"
            )
        response_provider = body.get("provider")
        if self.openrouter_provider is not None and (
            not isinstance(response_provider, str)
            or response_provider.casefold() != self.openrouter_provider.casefold()
        ):
            raise ValueError("Reranker response provider differs from pinned provider")
        results = body.get("results")
        if (
            not isinstance(results, list)
            or len(results) != len(texts)
            or any(
                not isinstance(item, dict) or type(item.get("index")) is not int
                for item in results
            )
        ):
            raise ValueError("Reranker results are invalid")
        scores_by_index = {
            item["index"]: item.get("relevance_score") for item in results
        }
        if len(scores_by_index) != len(texts) or set(scores_by_index) != set(
            range(len(texts))
        ):
            raise ValueError("Reranker result indexes are invalid")
        scores = np.asarray(
            [scores_by_index[i] for i in range(len(texts))], dtype=np.float32
        )
        if scores.shape != (len(texts),) or not np.isfinite(scores).all():
            raise ValueError("Reranker result scores are invalid")
        return scores, {
            "items": len(texts),
            "input_tokens": tokens,
            "response_model": response_model,
            "response_provider": response_provider,
        }
