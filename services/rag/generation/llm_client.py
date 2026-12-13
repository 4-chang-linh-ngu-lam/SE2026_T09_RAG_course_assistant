"""Provider-agnostic OpenAI-compatible HTTPS client for chat completions."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_LLM_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_LLM_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"


class LlmClientError(RuntimeError):
    """Sanitized upstream error (never contains API keys or request headers)."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise LlmClientError("redirects are disabled for upstream LLM calls")


class _ApproximateCounter:
    """Lightweight deterministic token-budget counter for hosted APIs."""

    identity = {"version": "nim-approx-counter-1", "unit": "tokens"}

    def count(self, text: str) -> int:
        return max(1, (len(text) + 3) // 4) if text else 0

    def count_messages(self, messages) -> int:
        total = 0
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, str):
                total += self.count(content) + 4
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        total += self.count(part.get("text", ""))
                    elif isinstance(part, dict) and part.get("type") == "image_url":
                        total += 256
                total += 4
        return total


class OpenAICompatGenerator:
    """Provider-agnostic OpenAI-compatible LLM adapter matching ``RagPipeline``'s ``generate(messages, schema)`` contract."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_LLM_MODEL,
        base_url: str = DEFAULT_LLM_BASE_URL,
        timeout_s: float = 45.0,
        max_tokens: int = 1024,
        context_tokens: int = 16384,
        temperature: float = 0.0,
        enable_thinking: bool = False,
        max_retries: int = 2,
        max_payload_bytes: int = 4_000_000,
        counter=None,
    ):
        key = (
            api_key
            if api_key is not None
            else (os.environ.get("LLM_API_KEY") or os.environ.get("NVIDIA_API_KEY"))
        )
        if not key:
            raise LlmClientError("LLM_API_KEY (or NVIDIA_API_KEY) is not configured")
        parsed = urllib.parse.urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise LlmClientError("explicit https base_url is required")
        self._api_key = key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self.max_tokens = int(max_tokens)
        self.max_new_tokens = self.max_tokens
        self.context_tokens = int(context_tokens)
        self.counter = counter or _ApproximateCounter()
        self.temperature = float(temperature)
        self.enable_thinking = bool(enable_thinking)
        self.max_retries = max(0, int(max_retries))
        self.max_payload_bytes = int(max_payload_bytes)
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        self.identity = {
            "adapter": "lumi-openai-compat-client-1",
            "provider": parsed.hostname,
            "model": self.model,
            "base_url": self.base_url,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "enable_thinking": self.enable_thinking,
        }

    def count_messages(self, messages) -> int:
        if callable(getattr(self.counter, "count_messages", None)):
            return self.counter.count_messages(messages)
        total = 0
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, str):
                total += self.counter.count(content) + 4
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        total += self.counter.count(part.get("text", ""))
                    elif isinstance(part, dict) and part.get("type") == "image_url":
                        total += 256
                total += 4
        return total

    def generate(
        self,
        messages,
        schema=None,
        *,
        max_tokens: int | None = None,
        enable_thinking: bool | None = None,
    ) -> dict:
        use_thinking = self.enable_thinking if enable_thinking is None else bool(enable_thinking)
        eff_max_tokens = (
            int(max_tokens)
            if max_tokens is not None
            else (max(self.max_tokens, 2048) if use_thinking else self.max_tokens)
        )
        send_messages = messages
        if use_thinking:
            send_messages = []
            for msg in messages:
                if (
                    isinstance(msg, dict)
                    and msg.get("role") == "system"
                    and isinstance(msg.get("content"), str)
                    and msg["content"].rstrip().endswith("/no_think")
                ):
                    cleaned = msg["content"].rstrip().removesuffix("/no_think").rstrip()
                    send_messages.append({**msg, "content": cleaned})
                else:
                    send_messages.append(msg)
        body: dict = {
            "model": self.model,
            "messages": send_messages,
            "temperature": self.temperature,
            "max_tokens": eff_max_tokens,
        }
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "rag_answer",
                    "strict": True,
                    "schema": schema,
                },
            }
        body["chat_template_kwargs"] = {"enable_thinking": use_thinking}

        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > self.max_payload_bytes:
            raise LlmClientError(
                f"request payload {len(encoded)} exceeds {self.max_payload_bytes} bytes"
            )

        url = f"{self.base_url}/chat/completions"
        last_error: Exception | None = None
        started = time.perf_counter()
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=encoded,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with self._opener.open(req, timeout=self.timeout_s) as resp:
                    raw = resp.read(2_000_000)
                parsed = json.loads(raw.decode("utf-8"))
                choices = parsed.get("choices") or []
                if not choices:
                    raise LlmClientError("upstream returned empty choices")
                msg = choices[0].get("message") or {}
                content = msg.get("content")
                if not isinstance(content, str) or not content.strip():
                    raise LlmClientError("upstream returned empty content")
                return {
                    "text": content,
                    "finish_reason": choices[0].get("finish_reason"),
                    "usage": parsed.get("usage") or {},
                    "seconds": round(time.perf_counter() - started, 3),
                }
            except urllib.error.HTTPError as exc:
                status = exc.code
                last_error = LlmClientError(f"LLM HTTP {status}", status=status)
                if status in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        delay = min(float(retry_after), 15.0) if retry_after else min(2.0 * (2**attempt), 10.0)
                    except (TypeError, ValueError):
                        delay = min(2.0 * (2**attempt), 10.0)
                    time.sleep(delay)
                    continue
                raise last_error from None
            except urllib.error.URLError as exc:
                last_error = LlmClientError(f"LLM network error: {type(exc.reason).__name__}")
                if attempt < self.max_retries:
                    time.sleep(min(2.0 * (2**attempt), 8.0))
                    continue
                raise last_error from None
            except TimeoutError:
                last_error = LlmClientError("LLM request timed out")
                if attempt < self.max_retries:
                    continue
                raise last_error from None
        raise last_error or LlmClientError("LLM request failed")
