"""Bounded llama.cpp loopback text generation. No downloads or external APIs."""
from __future__ import annotations

import inspect
import json
import math
from pathlib import Path
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

from ..embedding.bge_embedding import file_sha256
from .runtime.deadline import current_deadline, remaining


def _accepts_timeout(fn) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (AttributeError, TypeError, ValueError):
        return False
    return "timeout" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _resolve_deadline_timeout(timeout: float | None, max_cap: float | None = None) -> float | None:
    left = remaining(current_deadline())
    if left is not None and left <= 0:
        raise TimeoutError("generation deadline exhausted")
    if timeout is None:
        eff = left
    else:
        eff = float(timeout)
        if eff <= 0:
            raise TimeoutError("generation deadline exhausted")
        if left is not None:
            eff = min(eff, left)
    if eff is not None and max_cap is not None:
        eff = min(eff, float(max_cap))
    return eff


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise ValueError("local generation does not follow redirects")


class LlamaTokenCounter:
    def __init__(self, generator):
        self.generator = generator
        self.identity = {"kind": "local_llama_tokenize", "unit": "tokens",
            "model_sha256": generator.identity["model_sha256"], "add_special": False,
            "parse_special": True, "build_info": generator.identity["build_info"]}

    def count(self, text, timeout=None):
        eff = _resolve_deadline_timeout(timeout, getattr(self.generator, "timeout", None))
        req_kwargs = (
            {"timeout": eff}
            if eff is not None and _accepts_timeout(self.generator._request)
            else {}
        )
        response = self.generator._request(
            "/tokenize",
            {"content": text, "add_special": False, "parse_special": True},
            **req_kwargs,
        )
        ids = response.get("tokens")
        if not isinstance(ids, list) or any(type(x) is not int for x in ids):
            raise ValueError("invalid local tokenizer response")
        return len(ids)


class LlamaGenerator:
    def __init__(self, origin, *, model_path, server_path, provenance,
                 context_tokens=4096, max_new_tokens=512, timeout=180, output_ceiling=None):
        parsed = urllib.parse.urlsplit(origin)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment or not parsed.port):
            raise ValueError("explicit loopback HTTP origin/port required")
        if (type(context_tokens) is not int or not 512 <= context_tokens <= 32768
                or type(max_new_tokens) is not int or not 16 <= max_new_tokens <= 2048
                or max_new_tokens + 64 >= context_tokens):
            raise ValueError("invalid generator context/output budget")
        # Per-call max_new_tokens may not exceed this adapter-level ceiling.
        output_ceiling = max_new_tokens if output_ceiling is None else output_ceiling
        if (type(output_ceiling) is not int or not max_new_tokens <= output_ceiling <= 2048
                or output_ceiling + 64 >= context_tokens):
            raise ValueError("invalid generator output ceiling")
        self.output_ceiling = output_ceiling
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 600:
            raise ValueError("timeout must be in (0, 600]")
        if not isinstance(provenance, dict) or any(not isinstance(provenance.get(k), str)
                or not provenance[k] for k in ("repo", "revision", "variant")):
            raise ValueError("pinned generator artifact provenance required")
        self.origin, self.timeout = origin.rstrip("/"), timeout
        self.model_path = Path(model_path).resolve(strict=True)
        self.context_tokens, self.max_new_tokens = context_tokens, max_new_tokens
        self._default_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        self.opener = self._default_opener
        self._client_lock = threading.Lock()
        self._closed = False
        self._http_client = (
            httpx.Client(
                follow_redirects=False,
                timeout=self.timeout,
                trust_env=False,
                limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
            )
            if httpx is not None
            else None
        )
        self._props_lock = threading.Lock()
        self._props_ttl_seconds = 30.0
        try:
            props = self._props()
            self._cached_props = props
            self._props_checked_at = time.monotonic()
            digest = file_sha256(self.model_path)
            if provenance.get("sha256") is not None and provenance["sha256"] != digest:
                raise ValueError("generator model SHA256 mismatch")
            self.model = props["model_alias"]
            self.identity = {"adapter": "idp-local-llama-generator-1", "model_sha256": digest,
                "server_executable_sha256": file_sha256(server_path), "build_info": props["build_info"],
                "artifact_provenance": {k: provenance[k] for k in ("repo", "revision", "variant")},
                "context_tokens": context_tokens, "max_new_tokens": max_new_tokens,
                "output_ceiling": output_ceiling,
                "sampling": {"temperature": .7, "top_p": .8, "top_k": 20, "min_p": 0,
                             "presence_penalty": 1.5, "seed": 42, "thinking": False},
                "external_inference": False, "verifies_cpu_offload": False}
            self.counter = LlamaTokenCounter(self)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def close(self) -> None:
        lock = getattr(self, "_client_lock", None)
        if lock is not None:
            with lock:
                self._closed = True
                client = getattr(self, "_http_client", None)
                self._http_client = None
        else:
            self._closed = True
            client = getattr(self, "_http_client", None)
            self._http_client = None
        if client is not None:
            client.close()

    def _request(self, route, payload=None, *, timeout=None):
        left = remaining(current_deadline())
        if left is not None and left <= 0:
            raise TimeoutError("generation deadline exhausted")
        if timeout is None:
            request_timeout = self.timeout if left is None else max(0.001, min(left, self.timeout))
        else:
            bounded = float(timeout)
            if bounded <= 0:
                raise TimeoutError("generation deadline exhausted")
            if left is not None:
                bounded = min(bounded, left)
            request_timeout = max(0.001, min(bounded, self.timeout))
        call_deadline = time.monotonic() + request_timeout
        if route not in {"/props", "/tokenize", "/apply-template", "/v1/chat/completions"}:
            raise ValueError("unsupported local inference route")
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        if data is not None and len(data) > 1_000_000:
            raise ValueError("generation request byte limit")
        lock = getattr(self, "_client_lock", None)
        if lock is not None:
            with lock:
                closed = getattr(self, "_closed", False)
                client = getattr(self, "_http_client", None)
        else:
            closed = getattr(self, "_closed", False)
            client = getattr(self, "_http_client", None)
        using_default_opener = getattr(self, "opener", None) is getattr(
            self, "_default_opener", object()
        )
        if closed and using_default_opener:
            raise OSError("generator client is closed")
        if using_default_opener and client is not None and httpx is not None:
            method = "GET" if data is None else "POST"
            req_kwargs = (
                {}
                if data is None
                else {"content": data, "headers": {"Content-Type": "application/json"}}
            )
            try:
                with client.stream(method, self.origin + route, timeout=request_timeout, **req_kwargs) as resp:
                    if 300 <= resp.status_code < 400:
                        raise ValueError("local generation does not follow redirects")
                    if resp.status_code >= 400:
                        raise OSError(f"HTTP {resp.status_code}")
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        if time.monotonic() >= call_deadline:
                            raise TimeoutError("generation deadline exhausted")
                        chunks.extend(chunk)
                        if len(chunks) > 1_000_000:
                            raise ValueError("generation response byte limit")
                    raw = bytes(chunks)
            except httpx.TimeoutException as exc:
                raise TimeoutError(str(exc)) from exc
            except (httpx.HTTPError, RuntimeError) as exc:
                raise OSError(str(exc)) from exc
        else:
            request = urllib.request.Request(self.origin + route, data=data,
                headers={"Content-Type": "application/json"})
            try:
                with self.opener.open(request, timeout=request_timeout) as response:
                    raw = response.read(1_000_001)
            except urllib.error.URLError as exc:
                if isinstance(exc.reason, TimeoutError):
                    raise TimeoutError(str(exc.reason)) from exc
                raise
        if len(raw) > 1_000_000:
            raise ValueError("generation response byte limit")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("expected local server JSON object")
        return value

    def _props(self, timeout=None):
        eff = _resolve_deadline_timeout(timeout, getattr(self, "timeout", None))
        req_kwargs = {"timeout": eff} if eff is not None and _accepts_timeout(self._request) else {}
        props = self._request("/props", **req_kwargs)
        actual = Path(props.get("model_path", "")).resolve()
        settings = props.get("default_generation_settings", {})
        if (actual != self.model_path or settings.get("n_ctx") != self.context_tokens
                or props.get("total_slots") != 1 or not isinstance(props.get("model_alias"), str)
                or not isinstance(props.get("build_info"), (str, dict)) or not props["build_info"]):
            raise ValueError("server model/context/single-slot contract differs")
        return props

    def _invalidate_props_cache(self) -> None:
        lock = getattr(self, "_props_lock", None)
        if lock is not None:
            with lock:
                self._cached_props = None
                self._props_checked_at = None
        else:
            self._cached_props = None
            self._props_checked_at = None

    def _current_props(self, timeout=None):
        eff = _resolve_deadline_timeout(timeout, getattr(self, "timeout", None))
        props_kwargs = {"timeout": eff} if eff is not None and _accepts_timeout(self._props) else {}
        ttl = getattr(self, "_props_ttl_seconds", 0.0)
        if ttl <= 0:
            return self._props(**props_kwargs)
        lock = getattr(self, "_props_lock", None)
        if lock is not None:
            with lock:
                now = time.monotonic()
                checked_at = getattr(self, "_props_checked_at", None)
                cached = getattr(self, "_cached_props", None)
                if cached is not None and checked_at is not None and (now - checked_at) < ttl:
                    return cached
                props = self._props(**props_kwargs)
                self._cached_props = props
                self._props_checked_at = time.monotonic()
                return props
        now = time.monotonic()
        checked_at = getattr(self, "_props_checked_at", None)
        cached = getattr(self, "_cached_props", None)
        if cached is not None and checked_at is not None and (now - checked_at) < ttl:
            return cached
        props = self._props(**props_kwargs)
        self._cached_props = props
        self._props_checked_at = time.monotonic()
        return props

    def count_messages(self, messages, timeout=None):
        started_at = time.monotonic()
        eff = _resolve_deadline_timeout(timeout, getattr(self, "timeout", None))
        req_kwargs = {"timeout": eff} if eff is not None and _accepts_timeout(self._request) else {}
        prompt = self._request("/apply-template", {"messages": messages,
            "chat_template_kwargs": {"enable_thinking": False}}, **req_kwargs).get("prompt")
        if not isinstance(prompt, str):
            raise ValueError("chat template did not return a prompt")
        if eff is None:
            return self.counter.count(prompt)
        rem = eff - (time.monotonic() - started_at)
        if rem <= 0:
            raise TimeoutError("generation deadline exhausted")
        if _accepts_timeout(self.counter.count):
            return self.counter.count(prompt, timeout=rem)
        return self.counter.count(prompt)

    def generate(self, messages, schema, *, profile=None, max_new_tokens=None, seed=None, timeout=None):
        """Generate one grammar-constrained completion.

        Without keyword arguments the request is byte-identical to the original
        adapter (legacy sampling, seed 42, ``self.max_new_tokens``). ``profile``
        is a ``runtime.sampling.SamplingProfile``; ``max_new_tokens`` may not
        exceed ``self.output_ceiling``. ``timeout`` (seconds) caps this call below
        the adapter timeout so a caller's absolute deadline also bounds inference.
        """
        started_at = time.monotonic()
        eff_timeout = _resolve_deadline_timeout(timeout, getattr(self, "timeout", None))

        def _time_left() -> float | None:
            if eff_timeout is None:
                return None
            rem = eff_timeout - (time.monotonic() - started_at)
            if rem <= 0:
                raise TimeoutError("generation deadline exhausted before inference")
            return rem

        max_new = self.max_new_tokens if max_new_tokens is None else max_new_tokens
        if type(max_new) is not int or not 16 <= max_new <= self.output_ceiling:
            raise ValueError("per-call max_new_tokens outside adapter ceiling")
        if profile is None:
            if seed is not None:
                raise ValueError("seed requires an explicit sampling profile")
            sampling = {"temperature": .7, "top_p": .8, "top_k": 20, "min_p": 0,
                        "presence_penalty": 1.5, "seed": 42}
            cache_prompt = False
        else:
            fields = profile.request_fields(42 if seed is None else seed)
            cache_prompt = fields.pop("cache_prompt")
            sampling = fields
        rem = _time_left()
        props_kwargs = {"timeout": rem} if rem is not None and _accepts_timeout(self._current_props) else {}
        props = self._current_props(**props_kwargs)
        if props["model_alias"] != self.model or props["build_info"] != self.identity["build_info"]:
            raise ValueError("generator runtime changed after binding")
        rem = _time_left()
        count_kwargs = {"timeout": rem} if rem is not None and _accepts_timeout(self.count_messages) else {}
        try:
            tokens = self.count_messages(messages, **count_kwargs)
        except (OSError, TimeoutError, ValueError):
            self._invalidate_props_cache()
            raise
        if tokens + max_new + 64 > self.context_tokens:
            raise ValueError("complete chat prompt exceeds budget; truncation forbidden")
        started = time.perf_counter()
        call_timeout = _time_left()
        try:
            response = self._request("/v1/chat/completions", {"model": self.model, "messages": messages,
                "max_tokens": max_new, **sampling, "stream": False,
                "cache_prompt": cache_prompt, "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_object", "schema": schema}},
                **({} if call_timeout is None else {"timeout": call_timeout}))
        except (OSError, TimeoutError, ValueError):
            self._invalidate_props_cache()
            raise
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("expected one generator choice")
        choice = choices[0]
        message = choice.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str):
            raise ValueError("generator returned no text")
        return {"text": text, "finish_reason": choice.get("finish_reason"),
            "usage": response.get("usage", {}), "server_timings": response.get("timings", {}),
            "prompt_tokens_preflight": tokens, "seconds": time.perf_counter() - started,
            "max_new_tokens": max_new, "sampling": {**sampling, "cache_prompt": cache_prompt}}
