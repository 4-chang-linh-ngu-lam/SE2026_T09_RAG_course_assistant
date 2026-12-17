"""Provider-agnostic HTTP Cross-Encoder Reranker for Lumi TextRetriever.

Supports NVIDIA NIM Reranking API (``api_format="nim"``) and Jina/Cohere/TEI/vLLM
``standard`` rerank APIs with strict SSRF guards, no redirects, no implicit
LLM_API_KEY fallback, atomic batching over ``max_pairs``, pair-budget checking
without silent truncation, per-call deadline enforcement, and shared
``ServingCircuitBreaker``.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

try:
    import httpx
except ImportError:  # pragma: no cover - optional fallback when httpx is absent
    httpx = None

from ..embedding.http_embedding import (
    _ApproximateTokenCounter,
    _NoRedirect,
)
from ..embedding.http_embedding import (
    _validate_endpoint_url as validate_rerank_url,
)
from ..serving.circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)
from .text_reranking import PairBudgetError

RERANKER_VERSION = "lumi-cross-encoder-reranker-1"
DEFAULT_NIM_RERANK_URL = (
    "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking"
)
DEFAULT_RERANK_MODEL = "nvidia/nemotron-3.5-rerank-1b"


class HttpCrossEncoderReranker:
    """HTTP Cross-Encoder Reranker compatible with NIM, Jina, Cohere, and TEI/vLLM."""

    def __init__(
        self,
        *,
        url: str = DEFAULT_NIM_RERANK_URL,
        model: str = DEFAULT_RERANK_MODEL,
        api_key: str | None = None,
        api_format: str = "nim",
        timeout_s: float = 8.0,
        max_pairs: int = 64,
        max_tokens: int = 512,
        circuit_breaker: ServingCircuitBreaker | None = None,
        transport=None,
    ):
        if api_format not in {"nim", "standard"}:
            raise ValueError("api_format must be 'nim' or 'standard'")
        if type(max_pairs) is not int or not 1 <= max_pairs <= 256:
            raise ValueError("max_pairs must be an integer in 1..256")
        if type(max_tokens) is not int or not 8 <= max_tokens <= 8192:
            raise ValueError("pair max_tokens must be in 8..8192")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if api_key is not None and not isinstance(api_key, str):
            raise ValueError("api_key must be a string or None")

        self.url = validate_rerank_url(url)
        self.model = str(model).strip() or DEFAULT_RERANK_MODEL
        # Dedicated AI_RERANKER_API_KEY only — intentionally never falls back to LLM_API_KEY.
        self._api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        self.api_format = api_format
        self.timeout_s = float(timeout_s)
        self.max_pairs = max_pairs
        self.max_tokens = max_tokens
        self.circuit_breaker = circuit_breaker or ServingCircuitBreaker()
        self._transport = transport
        self._counter = _ApproximateTokenCounter(self.model)
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        self._http_client = (
            httpx.Client(
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                follow_redirects=False,
                trust_env=False,
            )
            if (httpx is not None and transport is None)
            else None
        )
        parsed = urllib.parse.urlsplit(self.url)
        self.identity = {
            "version": RERANKER_VERSION,
            "adapter": "http-cross-encoder-reranker-1",
            "host": parsed.hostname,
            "model": self.model,
            "api_format": self.api_format,
            "max_pairs": self.max_pairs,
            "max_pair_tokens": self.max_tokens,
        }

    def fits_pair_budget(self, query: str, text: str) -> bool:
        """Return whether ``(query, text)`` fits ``self.max_tokens`` without truncation."""
        if (
            not isinstance(query, str)
            or not query.strip()
            or not isinstance(text, str)
            or not text.strip()
        ):
            return False
        return self._counter.count(query) + self._counter.count(text) + 4 <= self.max_tokens

    def _build_payload(self, query: str, documents: list[str]) -> dict:
        if self.api_format == "nim":
            return {
                "model": self.model,
                "query": {"text": query},
                "passages": [{"text": doc} for doc in documents],
            }
        return {
            "model": self.model,
            "query": query,
            "documents": list(documents),
            "return_documents": False,
        }

    def _parse_scores(self, body: dict, count: int) -> np.ndarray:
        items = body.get("rankings") if self.api_format == "nim" else body.get("results")
        if not isinstance(items, list):
            items = body.get("results") if self.api_format == "nim" else body.get("rankings")
        if not isinstance(items, list) or len(items) != count:
            raise ValueError("reranker response count mismatch")
        scores = np.full((count,), np.nan, dtype=np.float32)
        for entry in items:
            if not isinstance(entry, dict):
                raise ValueError("invalid reranker item")  # noqa: TRY004
            idx = entry.get("index")
            val = entry.get("logit", entry.get("relevance_score", entry.get("score")))
            if (
                type(idx) is not int
                or not (0 <= idx < count)
                or isinstance(val, bool)
                or not isinstance(val, (int, float))
            ):
                raise ValueError("invalid reranker index or score")
            scores[idx] = float(val)
        if not np.isfinite(scores).all():
            raise ValueError("non-finite reranker scores")
        return scores

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def _send_batch(self, payload: dict, *, timeout_s: float) -> dict:
        self.circuit_breaker.before_call()
        try:
            if self._transport is not None:
                body = self._transport(self.url, payload)
            else:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                }
                if self._api_key:
                    headers["Authorization"] = f"Bearer {self._api_key}"
                if self._http_client is not None:
                    try:
                        resp = self._http_client.post(
                            self.url, content=data, headers=headers, timeout=timeout_s
                        )
                    except httpx.TimeoutException as exc:
                        raise TimeoutError(str(exc)) from exc
                    except httpx.HTTPError as exc:
                        raise OSError(str(exc)) from exc
                    if 300 <= resp.status_code < 400:
                        raise urllib.error.HTTPError(
                            self.url, resp.status_code, "redirect blocked", resp.headers, None
                        )
                    if resp.status_code >= 400:
                        raise urllib.error.HTTPError(
                            self.url, resp.status_code, resp.reason_phrase, resp.headers, None
                        )
                    body = resp.json()
                else:
                    req = urllib.request.Request(
                        self.url, data=data, headers=headers, method="POST"
                    )
                    with self._opener.open(req, timeout=timeout_s) as resp:
                        raw = resp.read().decode("utf-8", errors="replace")
                    body = json.loads(raw)
        except CircuitOpenError:
            raise
        except urllib.error.HTTPError as exc:
            if is_breaker_failure_status(exc.code):
                self.circuit_breaker.record_failure()
            else:
                self.circuit_breaker.record_success()
            raise RuntimeError(f"reranker HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            self.circuit_breaker.record_failure()
            raise RuntimeError(f"reranker request failed: {type(exc).__name__}") from exc

        if not isinstance(body, dict):
            self.circuit_breaker.record_success()
            raise ValueError("reranker response must be a JSON object")  # noqa: TRY004
        self.circuit_breaker.record_success()
        return body

    def score(
        self,
        query: str,
        documents: list[str],
        *,
        deadline: float | None = None,
    ) -> tuple[np.ndarray, dict]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("nonempty query required")
        if not isinstance(documents, (list, tuple)):
            raise ValueError("documents sequence required")  # noqa: TRY004
        if not documents:
            return np.zeros((0,), dtype=np.float32), {
                "backend": "http",
                "pairs": 0,
                "elapsed_ms": 0.0,
            }
        docs = list(documents)
        for doc in docs:
            if not isinstance(doc, str) or not doc.strip():
                raise ValueError("nonempty candidate texts required")
            if not self.fits_pair_budget(query, doc):
                raise PairBudgetError("cross-encoder pair overflow; truncation is forbidden")

        started = time.perf_counter()
        all_scores: list[np.ndarray] = []
        batches = 0
        for start in range(0, len(docs), self.max_pairs):
            call_timeout = self.timeout_s
            if deadline is not None:
                remaining = float(deadline) - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("reranker deadline exhausted")
                call_timeout = min(call_timeout, remaining)
            batch = docs[start : start + self.max_pairs]
            payload = self._build_payload(query, batch)
            body = self._send_batch(payload, timeout_s=call_timeout)
            all_scores.append(self._parse_scores(body, len(batch)))
            batches += 1

        combined = np.concatenate(all_scores).astype(np.float32) if all_scores else np.zeros((0,), dtype=np.float32)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return combined, {
            "backend": "http",
            "model": self.model,
            "api_format": self.api_format,
            "pairs": len(docs),
            "batches": batches,
            "elapsed_ms": elapsed_ms,
        }


__all__ = [
    "DEFAULT_NIM_RERANK_URL",
    "DEFAULT_RERANK_MODEL",
    "RERANKER_VERSION",
    "HttpCrossEncoderReranker",
    "validate_rerank_url",
]
