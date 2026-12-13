"""Provider-agnostic OpenAI/NIM/TEI/OpenRouter HTTP Embedding adapter (``/v1/embeddings``).

Eliminates local ONNX BGE-M3 model files so the RAG stack can run 100% API-driven.
Implements the same ``encode(texts, *, role, batch_size)`` and ``identity`` contract
as ``OnnxBgeM3``.
"""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

HTTP_EMBEDDING_VERSION = "idp-http-embedding-1"
DEFAULT_EMBEDDING_URL = "https://integrate.api.nvidia.com/v1/embeddings"
DEFAULT_EMBEDDING_MODEL = "baai/bge-m3"


class _ApproximateTokenCounter:
    """Zero-file token counter for API-only deployments (no local tokenizer.json needed)."""

    def __init__(self, model: str):
        self.identity = {
            "adapter": "http-embedding-token-counter-1",
            "model": model,
            "unit": "tokens",
        }

    def count(self, text: str) -> int:
        if not isinstance(text, str) or not text:
            return 0
        # Conservative Vietnamese/UTF-8 BPE approximation (~1.35 tokens/word, >= len/3.5)
        words = len(text.split())
        by_chars = math.ceil(len(text) / 3.5)
        return max(1, int(math.ceil(words * 1.35)), by_chars)


def _validate_endpoint_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("embedding endpoint URL must be valid http(s)")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("non-local embedding endpoint must use https://")
    return url.strip()


class HttpEmbeddingEncoder:
    """HTTP ``/v1/embeddings`` encoder compatible with NVIDIA NIM, OpenAI, OpenRouter, and TEI."""

    def __init__(
        self,
        *,
        endpoint_url: str = DEFAULT_EMBEDDING_URL,
        model: str = DEFAULT_EMBEDDING_MODEL,
        api_key: str | None = None,
        dimension: int = 1024,
        max_tokens: int = 512,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        send_input_type: bool | None = None,
        query_prefix: str = "",
        passage_prefix: str = "",
        transport=None,
    ):
        import numpy as np

        self.np = np
        self.endpoint_url = _validate_endpoint_url(endpoint_url)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("nonempty embedding model name required")
        if type(dimension) is not int or not 32 <= dimension <= 8192:
            raise ValueError("dimension must be an integer in 32..8192")
        if type(max_tokens) is not int or not 8 <= max_tokens <= 8192:
            raise ValueError("max_tokens must be an integer in 8..8192")
        self.model = model.strip()
        self.api_key = api_key
        self.dimension = dimension
        self.max_tokens = max_tokens
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self.send_input_type = (
            ("nvidia.com" in self.endpoint_url.lower())
            if send_input_type is None
            else bool(send_input_type)
        )
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        self._transport = transport
        self.counter = _ApproximateTokenCounter(self.model)
        self.identity = {
            "adapter": HTTP_EMBEDDING_VERSION,
            "model": self.model,
            "endpoint_url": self.endpoint_url,
            "dimension": self.dimension,
            "pooling": "api_l2",
            "max_input_tokens": self.max_tokens,
            "query_prefix": self.query_prefix,
            "passage_prefix": self.passage_prefix,
        }

    def _post_json(self, payload: dict) -> dict:
        if self._transport is not None:
            return self._transport(self.endpoint_url, payload)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                self.endpoint_url, data=body, headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                last_err = err
                if err.code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    time.sleep(min(8.0, 0.5 * (2**attempt)))
                    continue
                raise RuntimeError(f"embedding HTTP {err.code}") from err
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                last_err = err
                if attempt < self.max_retries:
                    time.sleep(min(8.0, 0.5 * (2**attempt)))
                    continue
                raise RuntimeError(f"embedding transport error: {type(err).__name__}") from err
        raise RuntimeError(f"embedding failed: {last_err}")

    def encode(
        self,
        texts,
        *,
        role: str = "passage",
        cache_dir=None,
        cache_queries: bool = False,
        batch_size: int = 16,
        progress=None,
    ):
        np = self.np
        if role not in {"query", "passage"} or type(batch_size) is not int or not 1 <= batch_size <= 128:
            raise ValueError("valid role and batch_size in 1..128 required")
        if not isinstance(texts, (list, tuple)) or not texts or any(
            not isinstance(t, str) or not t.strip() for t in texts
        ):
            raise ValueError("nonempty text inputs required")

        prefix = self.query_prefix if role == "query" else self.passage_prefix
        prepared = [prefix + t for t in texts]
        started = time.perf_counter()
        all_vecs: list[list[float]] = []

        for offset in range(0, len(prepared), batch_size):
            batch = prepared[offset : offset + batch_size]
            payload: dict = {
                "model": self.model,
                "input": batch,
                "encoding_format": "float",
            }
            if self.send_input_type:
                payload["input_type"] = role
            resp = self._post_json(payload)
            data = resp.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise ValueError("embedding API returned mismatched batch size")
            # Respect OpenAI `index` ordering if present
            if all(isinstance(item, dict) and isinstance(item.get("index"), int) for item in data):
                data = sorted(data, key=lambda item: item["index"])
            for item in data:
                emb = item.get("embedding")
                if not isinstance(emb, list) or len(emb) != self.dimension:
                    raise ValueError(
                        f"embedding dimension mismatch: expected {self.dimension}, "
                        f"got {len(emb) if isinstance(emb, list) else type(emb).__name__}"
                    )
                all_vecs.append(emb)
            if callable(progress):
                progress(len(all_vecs), len(prepared))

        arr = np.asarray(all_vecs, dtype=np.float32)
        if not np.isfinite(arr).all():
            raise ValueError("embedding API returned non-finite values")
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        if (norms <= 0).any():
            raise ValueError("embedding API returned zero-norm vector")
        arr = (arr / norms).astype(np.float32)
        elapsed = time.perf_counter() - started
        stats = {
            "count": len(texts),
            "role": role,
            "seconds": round(elapsed, 4),
            "model": self.model,
        }
        return arr, stats
