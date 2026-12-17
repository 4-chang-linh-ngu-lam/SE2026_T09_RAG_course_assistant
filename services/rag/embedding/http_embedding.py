"""Provider-agnostic OpenAI/NIM/TEI/OpenRouter HTTP Embedding adapter (``/v1/embeddings``).

Eliminates local ONNX BGE-M3 model files so the RAG stack can run 100% API-driven.
"""
from __future__ import annotations

import contextvars
import hashlib
import ipaddress
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

try:
    import httpx
except ImportError:  # pragma: no cover - optional fallback when httpx is absent
    httpx = None

from ..serving.circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)
from .contracts import (
    CANARY_TEXTS,
    compatible_encoder_identity,
    read_cached_vector,
    write_cached_vector,
)

HTTP_EMBEDDING_VERSION = "idp-http-embedding-1"
DEFAULT_EMBEDDING_URL = "https://integrate.api.nvidia.com/v1/embeddings"
DEFAULT_EMBEDDING_MODEL = "baai/bge-m3"
_SINGLE_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_BLOCKED_METADATA_HOSTS = frozenset({"metadata", "metadata.google.internal"})
_CALL_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "embedding_call_deadline", default=None
)


class EmbeddingDeadlineExceeded(TimeoutError):
    """The caller's deadline ran out before the embedding service answered."""


@contextmanager
def embedding_deadline(deadline: float | None):
    """Bound embedding requests made in this context by ``deadline`` (``time.monotonic()``).

    Nested blocks keep the earlier deadline. Context variables do not cross into
    thread-pool workers, so a worker must open its own block.
    """
    current = _CALL_DEADLINE.get()
    if deadline is None or (current is not None and current <= deadline):
        effective = current
    else:
        effective = deadline
    token = _CALL_DEADLINE.set(effective)
    try:
        yield
    finally:
        _CALL_DEADLINE.reset(token)


def _is_timeout(err: BaseException) -> bool:
    return isinstance(err, TimeoutError) or isinstance(
        getattr(err, "reason", None), TimeoutError
    )


class EmbeddingResponseError(RuntimeError):
    """The embedding service answered with an unusable payload.

    A provider fault (short batch, wrong dimension, NaN, zero vector, bad body),
    not a property of the input: callers retry it like a transport error.
    """


class _ApproximateTokenCounter:
    """Zero-file token counter, used only when no tokenizer.json is configured.

    Calibrated on 2,659 real chunks (Vietnamese textbooks with LaTeX, English
    scans) against the BGE-M3 tokenizer: each symbol and every second digit is
    about one token, so LaTeX is not undercounted. It overcounts by ~15% at the
    median; 5% of inputs are undercounted by more than 10% (worst 1.75x).
    Configure ``tokenizer_path`` for an exact budget.
    """

    def __init__(self, model: str):
        self.identity = {
            "adapter": "http-embedding-token-counter-2",
            "model": model,
            "unit": "tokens",
        }

    def count(self, text: str) -> int:
        if not isinstance(text, str) or not text:
            return 0
        words = len(text.split())
        symbols = digits = 0
        for ch in text:
            if ch.isdigit():
                digits += 1
            elif not ch.isalnum() and not ch.isspace():
                symbols += 1
        by_words = math.ceil(words * 1.4 + symbols * 1.1 + digits / 2)
        return max(1, by_words, math.ceil(len(text) / 3.0))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Bearer tokens and SSRF checks cannot be bypassed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirects are disallowed for embedding requests ({code})",
            headers,
            fp,
        )


def _validate_endpoint_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("embedding endpoint URL must be valid http(s)")
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("embedding endpoint URL must be valid http(s)")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("embedding endpoint URL must not contain credentials")
    raw_host = (parsed.hostname or "").strip().lower()
    if not raw_host or raw_host.endswith(".") or raw_host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("invalid or blocked embedding endpoint host")

    try:
        ip = ipaddress.ip_address(raw_host)
    except ValueError:
        ip = None

    if ip is not None:
        if ip.is_unspecified or ip.is_link_local or ip.is_multicast:
            raise ValueError("link-local, unspecified, or multicast embedding IPs are blocked")
        if parsed.scheme == "http" and not ip.is_loopback:
            raise ValueError("non-loopback IP embedding endpoint must use https://")
        return cleaned

    if parsed.scheme == "http":
        is_single_label = (
            "." not in raw_host
            and bool(_SINGLE_LABEL_RE.fullmatch(raw_host))
            and not raw_host.isdigit()
            and not raw_host.startswith("0x")
        )
        if raw_host != "localhost" and not is_single_label:
            raise ValueError("non-local dotted embedding endpoint must use https://")
    return cleaned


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
        circuit_breaker: ServingCircuitBreaker | None = None,
        transport=None,
        tokenizer_path: str | Path | None = None,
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
        if api_key is not None and not isinstance(api_key, str):
            raise ValueError("api_key must be a string or None")
        self.model = model.strip()
        self.api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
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
        self.circuit_breaker = circuit_breaker or ServingCircuitBreaker()
        self._transport = transport
        self._opener = urllib.request.build_opener(_NoRedirect())
        self._http_client = (
            httpx.Client(
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                follow_redirects=False,
                trust_env=False,
            )
            if (httpx is not None and transport is None)
            else None
        )
        self._canary_vectors: list[list[float]] | None = None
        self._canary_vector: list[float] | None = None
        if tokenizer_path is not None and str(tokenizer_path).strip():
            # The served model's own tokenizer: chunk budgets are exact token
            # counts. A configured path that does not load fails construction
            # instead of silently changing every chunk boundary.
            from ..chunking.token_budget import LocalTokenizer

            self.counter = LocalTokenizer(tokenizer_path)
        else:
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
            # Chunk boundaries depend on it: a corpus built with another counter
            # is stale, not compatible.
            "token_counter": dict(self.counter.identity),
        }

    def _validate(self, value) -> bool:
        np = self.np
        return (
            isinstance(value, np.ndarray)
            and value.shape == (self.dimension,)
            and value.dtype == np.float32
            and bool(np.isfinite(value).all())
            and 0.999 <= float(np.linalg.norm(value)) <= 1.001
        )

    def canary_vectors(self) -> list[list[float]]:
        if self._canary_vectors is None:
            vectors, _ = self.encode(
                list(CANARY_TEXTS), role="query", batch_size=len(CANARY_TEXTS)
            )
            self._canary_vectors = [[float(x) for x in row.tolist()] for row in vectors]
            self._canary_vector = list(self._canary_vectors[0])
        return [list(v) for v in self._canary_vectors]

    def canary_vector(self) -> list[float]:
        return list(self.canary_vectors()[0])

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def _send_once(self, payload: dict, timeout_s: float | None = None) -> dict:
        if self._transport is not None:
            return self._transport(self.endpoint_url, payload)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        timeout = self.timeout_s if timeout_s is None else timeout_s
        if self._http_client is not None:
            try:
                resp = self._http_client.post(
                    self.endpoint_url, content=body, headers=headers, timeout=timeout
                )
            except httpx.TimeoutException as err:
                raise TimeoutError(str(err)) from err
            except httpx.HTTPError as err:
                raise OSError(str(err)) from err
            if 300 <= resp.status_code < 400:
                raise urllib.error.HTTPError(
                    self.endpoint_url, resp.status_code, "redirect blocked", resp.headers, None
                )
            if resp.status_code >= 400:
                raise urllib.error.HTTPError(
                    self.endpoint_url, resp.status_code, resp.reason_phrase, resp.headers, None
                )
            return resp.json()
        req = urllib.request.Request(
            self.endpoint_url, data=body, headers=headers, method="POST"
        )
        with self._opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, payload: dict) -> dict:
        """POST with retries; the breaker sees one outcome per request, not per attempt.

        Server errors, 429, 401/403 (a revoked or wrong key is an outage for every
        caller) and transport errors count as failures; other 4xx mean the service
        answered, so they count as a success for the breaker.

        Inside ``embedding_deadline`` each attempt's timeout and every retry wait fit
        in the time left; running out raises ``EmbeddingDeadlineExceeded`` and records
        nothing on the breaker, since the caller's budget ended, not the service.
        """
        last_err: Exception | None = None
        deadline = _CALL_DEADLINE.get()
        self.circuit_breaker.before_call()
        for attempt in range(self.max_retries + 1):
            timeout = self.timeout_s
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EmbeddingDeadlineExceeded("embedding deadline exceeded") from last_err
                timeout = min(timeout, remaining)
            cut_short = timeout < self.timeout_s
            try:
                result = self._send_once(payload, timeout)
            except urllib.error.HTTPError as err:
                last_err = err
                if is_breaker_failure_status(err.code):
                    retry_after = self._parse_retry_after(err)
                    if attempt < self.max_retries and self._wait_before_retry(
                        attempt, deadline, retry_after=retry_after
                    ):
                        continue
                    self.circuit_breaker.record_failure()
                    raise RuntimeError(f"embedding HTTP {err.code}") from err
                if err.code in (401, 403):
                    self.circuit_breaker.record_failure()
                else:
                    self.circuit_breaker.record_success()  # Reachable; this request was bad.
                raise RuntimeError(f"embedding HTTP {err.code}") from err
            except CircuitOpenError:
                raise
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as err:
                last_err = err
                if attempt < self.max_retries and self._wait_before_retry(attempt, deadline):
                    continue
                if cut_short and _is_timeout(err):
                    raise EmbeddingDeadlineExceeded("embedding deadline exceeded") from err
                self.circuit_breaker.record_failure()
                raise RuntimeError(
                    f"embedding transport error: {type(err).__name__}"
                ) from err
            self.circuit_breaker.record_success()
            return result
        raise RuntimeError(f"embedding failed: {last_err}")

    @staticmethod
    def _parse_retry_after(err: urllib.error.HTTPError) -> float | None:
        headers = getattr(err, "headers", None)
        if headers is None:
            return None
        raw = headers.get("Retry-After") if hasattr(headers, "get") else None
        if not raw:
            return None
        try:
            value = float(str(raw).strip())
        except ValueError:
            return None
        return value if math.isfinite(value) and value >= 0 else None

    @staticmethod
    def _wait_before_retry(
        attempt: int, deadline: float | None, *, retry_after: float | None = None
    ) -> bool:
        """Sleep the backoff and return True, or return False if it would pass the deadline."""
        delay = min(8.0, 0.5 * (2**attempt))
        if retry_after is not None:
            delay = min(30.0, max(delay, retry_after))
        if deadline is not None and time.monotonic() + delay >= deadline:
            return False
        time.sleep(delay)
        return True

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
        if (
            not isinstance(texts, (list, tuple))
            or not texts
            or any(not isinstance(t, str) or not t.strip() for t in texts)
        ):
            raise ValueError("nonempty text inputs required")

        cache = Path(cache_dir) if cache_dir and (role == "passage" or cache_queries) else None
        if cache is not None:
            cache.mkdir(parents=True, exist_ok=True)
        profile = json.dumps(
            compatible_encoder_identity(self.identity),
            sort_keys=True,
            allow_nan=False,
        )
        prefix = self.query_prefix if role == "query" else self.passage_prefix
        vectors: list = [None] * len(texts)
        pending_by_key: dict[str, tuple[list[int], str, str]] = {}
        cached_in_call: dict[str, object] = {}
        counts: list[int] = []
        cache_hits = 0
        started = time.perf_counter()

        for index, text in enumerate(texts):
            prepared_text = prefix + text
            counts.append(self.counter.count(prepared_text))
            key = hashlib.sha256((profile + role + "\0" + text).encode()).hexdigest()
            if key in cached_in_call:
                vectors[index] = cached_in_call[key]
                cache_hits += 1
                continue
            if cache is not None:
                cached_vec = read_cached_vector(cache, key, self._validate)
                if cached_vec is not None:
                    vectors[index] = cached_vec
                    cached_in_call[key] = cached_vec
                    cache_hits += 1
                    continue
            if key in pending_by_key:
                pending_by_key[key][0].append(index)
            else:
                pending_by_key[key] = ([index], prepared_text, key)

        pending = list(pending_by_key.values())
        completed_texts = cache_hits
        for offset in range(0, len(pending), batch_size):
            batch = pending[offset : offset + batch_size]
            payload: dict = {
                "model": self.model,
                "input": [prepared_text for _, prepared_text, _ in batch],
                "encoding_format": "float",
            }
            if self.send_input_type:
                payload["input_type"] = role
            resp = self._post_json(payload)
            if not isinstance(resp, dict):
                raise EmbeddingResponseError("embedding API returned invalid payload")
            data = resp.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise EmbeddingResponseError("embedding API returned mismatched batch size")
            if all(isinstance(item, dict) and isinstance(item.get("index"), int) for item in data):
                data = sorted(data, key=lambda item: item["index"])

            raw_vecs: list[list[float]] = []
            for item in data:
                emb = item.get("embedding") if isinstance(item, dict) else None
                if not isinstance(emb, list) or len(emb) != self.dimension:
                    raise EmbeddingResponseError(
                        f"embedding dimension mismatch: expected {self.dimension}, "
                        f"got {len(emb) if isinstance(emb, list) else type(emb).__name__}"
                    )
                raw_vecs.append(emb)

            arr = np.asarray(raw_vecs, dtype=np.float32)
            if not np.isfinite(arr).all():
                raise EmbeddingResponseError("embedding API returned non-finite values")
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            if (norms <= 0).any():
                raise EmbeddingResponseError("embedding API returned zero-norm vector")
            arr = (arr / norms).astype(np.float32)

            for row, (indices, _, key) in enumerate(batch):
                vec = arr[row]
                if not self._validate(vec):
                    raise EmbeddingResponseError("invalid embedding vector after normalization")
                for index in indices:
                    vectors[index] = vec
                cached_in_call[key] = vec
                if cache is not None:
                    write_cached_vector(cache, key, vec)
                completed_texts += len(indices)

            if callable(progress):
                progress(completed_texts, len(texts))

        stacked = (
            np.stack(vectors)
            if vectors
            else np.empty((0, self.dimension), dtype=np.float32)
        )
        elapsed = time.perf_counter() - started
        stats = {
            "count": len(texts),
            "items": len(texts),
            "role": role,
            "seconds": round(elapsed, 4),
            "model": self.model,
            "cache_hits": cache_hits,
            "input_tokens": sum(counts),
            "max_input_tokens_observed": max(counts, default=0),
            "batch_size": batch_size,
            "truncated_queries": 0,
        }
        return stacked, stats
