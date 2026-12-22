"""OpenAI-compatible / DeepSeek chat completions adapter for GroundedTaskPipeline."""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Callable
from urllib.parse import urlsplit

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

from ..serving.circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)
from .contracts.errors import TransientGenerationError
from .runtime.deadline import current_deadline, remaining

_TRANSIENT_HTTP_STATUSES = frozenset({429, 502, 503, 504})
_RETRY_BACKOFF_SECONDS = (1.0, 2.5, 5.0)
_STREAM_LOCAL = threading.local()


def _current_stream_sink() -> Callable[[str | None], None] | None:
    return getattr(_STREAM_LOCAL, "sink", None)


@contextmanager
def stream_token_sink(sink: Callable[[str | None], None] | None):
    """Attach an opt-in token-delta callback on the current thread for SSE streaming.

    Passing ``None`` to *sink* signals the start of a new completion attempt so
    stateful incremental extractors can reset cleanly on retries.
    """
    prev = getattr(_STREAM_LOCAL, "sink", None)
    _STREAM_LOCAL.sink = sink
    try:
        yield
    finally:
        _STREAM_LOCAL.sink = prev


def _retry_delay_seconds(resp, attempt: int) -> float:
    default_delay = _RETRY_BACKOFF_SECONDS[min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)]
    header = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
    if isinstance(header, str):
        try:
            parsed = float(header.strip())
            if math.isfinite(parsed) and 0 < parsed <= 15:
                return parsed
        except ValueError:
            pass
    return default_delay


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            newurl, code, f"redirect blocked ({code})", headers, fp
        )


def _compact_schema_for_prompt(node: Any) -> Any:
    """Replace huge citation quote/sentence-ID enums with concise prompt constraints."""
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            id_spec = props.get("id")
            quote_spec = props.get("quote")
            if (
                isinstance(id_spec, dict)
                and isinstance(id_spec.get("const"), str)
                and isinstance(quote_spec, dict)
                and isinstance(quote_spec.get("enum"), list)
            ):
                compact_props = {
                    k: (
                        {
                            "type": "string",
                            "minLength": quote_spec.get("minLength", 3),
                            "maxLength": quote_spec.get("maxLength", 160),
                            "description": (
                                "Exact verbatim sentence or clause copied from this source's "
                                "text in evidence"
                            ),
                        }
                        if k == "quote"
                        else _compact_schema_for_prompt(v)
                    )
                    for k, v in props.items()
                }
                return {**node, "properties": compact_props}
            cite_spec = props.get("cite")
            if (
                isinstance(cite_spec, dict)
                and cite_spec.get("type") == "array"
                and isinstance(cite_spec.get("items"), dict)
                and isinstance(cite_spec["items"].get("enum"), list)
                and len(cite_spec["items"]["enum"]) > 12
            ):
                compact_cite = {
                    **cite_spec,
                    "items": {
                        "type": "string",
                        "description": 'Sentence ID from evidence brackets, e.g. "S1.1"',
                    },
                }
                return {
                    **node,
                    "properties": {
                        k: (compact_cite if k == "cite" else _compact_schema_for_prompt(v))
                        for k, v in props.items()
                    },
                }
        return {k: _compact_schema_for_prompt(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_compact_schema_for_prompt(item) for item in node]
    return node


def _has_cite_id_schema(node: Any) -> bool:
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict) and "cite" in props:
            return True
        return any(_has_cite_id_schema(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_cite_id_schema(item) for item in node)
    return False


def _schema_instruction(schema: dict[str, Any]) -> str:
    compact = json.dumps(
        _compact_schema_for_prompt(schema),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if _has_cite_id_schema(schema):
        return (
            "Respond with ONE valid JSON object only (no markdown fences, no extra prose) "
            'matching this JSON Schema. For "cite", list 1-2 exact sentence IDs from the [S1.1] '
            f"tags in evidence (without brackets):\n{compact}"
        )
    return (
        "You MUST respond with a single valid JSON object (no markdown fences, no extra prose) "
        'that strictly conforms to this JSON Schema. Whenever a field specifies "enum" or '
        '"const", copy an exact value verbatim. For citation "quote" fields, copy an exact '
        "verbatim sentence or clause (3-160 chars) directly from the referenced source's text "
        f"in the evidence without altering wording:\n{compact}"
    )


def _extract_quote_enums(node: Any, out: dict[str, list[str]]) -> None:
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            id_spec = props.get("id")
            quote_spec = props.get("quote")
            if (
                isinstance(id_spec, dict)
                and isinstance(id_spec.get("const"), str)
                and isinstance(quote_spec, dict)
                and isinstance(quote_spec.get("enum"), list)
            ):
                snippets = [s for s in quote_spec["enum"] if isinstance(s, str)]
                if snippets:
                    out.setdefault(id_spec["const"], []).extend(snippets)
        for value in node.values():
            _extract_quote_enums(value, out)
    elif isinstance(node, list):
        for item in node:
            _extract_quote_enums(item, out)


def _match_quote_enums(quote: str, snippets: list[str], *, max_snippets: int = 1) -> list[str]:
    if not snippets:
        return []
    if quote in snippets:
        return [quote]
    q_norm = " ".join(quote.split()).lower()
    if not q_norm:
        return []
    ordered = sorted(snippets, key=lambda s: (len(s.strip()) < 15, len(s)))
    for snippet in ordered:
        if " ".join(snippet.split()).lower() == q_norm:
            return [snippet]
    for snippet in ordered:
        s_norm = " ".join(snippet.split()).lower()
        if len(q_norm) >= 16 and q_norm in s_norm:
            return [snippet]
        if len(s_norm) >= 15 and s_norm in q_norm and len(s_norm) / len(q_norm) >= 0.75:
            return [snippet]

    if len(q_norm) < 16:
        return []

    # Multiline/composite verbatim quote spanning two adjacent source snippets
    # (e.g. a lead-in line followed by a formula or wrapped line): only snap
    # when verified enum snippets cover >= 75% of the non-space quote text.
    covered = [False] * len(q_norm)
    matched: list[tuple[int, int, str]] = []
    by_longest = sorted(snippets, key=len, reverse=True)
    for snippet in by_longest:
        s_norm = " ".join(snippet.split()).lower()
        s_core = s_norm.lstrip("•-*–— ").rstrip(".,;:")
        if len(s_core) < 8:
            continue
        pos = q_norm.find(s_core)
        if pos != -1:
            end = pos + len(s_core)
            if not all(covered[pos:end]):
                for i in range(pos, end):
                    covered[i] = True
                matched.append((pos, end - pos, snippet))
    if not matched:
        return []
    # Also allow an uncovered tail/head fragment (>= 10 chars) that is an exact
    # verbatim substring of an offered snippet (e.g. truncated formula line).
    idx = 0
    while idx < len(q_norm):
        if covered[idx] or q_norm[idx].isspace():
            idx += 1
            continue
        end = idx
        while end < len(q_norm) and not covered[end]:
            end += 1
        frag = q_norm[idx:end].strip(" \t\r\n.,;:-•")
        if len(frag) >= 10:
            for snippet in ordered:
                s_norm = " ".join(snippet.split()).lower()
                if frag in s_norm:
                    for i in range(idx, end):
                        covered[i] = True
                    matched.append((idx, len(frag), snippet))
                    break
        idx = end

    nonspace = [i for i, ch in enumerate(q_norm) if not ch.isspace()]
    if not nonspace:
        return []
    coverage = sum(1 for i in nonspace if covered[i]) / len(nonspace)
    if coverage < 0.75:
        return []
    matched.sort(key=lambda item: (-item[1], item[0]))
    selected = []
    for _, _, snip in matched:
        if snip not in selected:
            selected.append(snip)
            if len(selected) >= max(1, max_snippets):
                break
    return selected


def _match_quote_enum(quote: str, snippets: list[str]) -> str | None:
    hits = _match_quote_enums(quote, snippets, max_snippets=1)
    return hits[0] if hits else None


def _snap_quote_enums(node: Any, enums_by_id: dict[str, list[str]]) -> Any:
    if isinstance(node, dict):
        if (
            isinstance(node.get("id"), str)
            and isinstance(node.get("quote"), str)
            and node["id"] in enums_by_id
        ):
            matched = _match_quote_enum(node["quote"], enums_by_id[node["id"]])
            if matched is not None:
                node["quote"] = matched
            return node
        for key, value in node.items():
            if key in ("evidence", "quotes") and isinstance(value, list):
                expanded = []
                max_expand = 2 if len(value) == 1 else 1
                for item in value:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("id"), str)
                        and isinstance(item.get("quote"), str)
                        and item["id"] in enums_by_id
                    ):
                        hits = _match_quote_enums(
                            item["quote"], enums_by_id[item["id"]], max_snippets=max_expand
                        )
                        if hits:
                            for hit in hits:
                                expanded.append({**item, "quote": hit})
                            continue
                    expanded.append(_snap_quote_enums(item, enums_by_id))
                deduped = []
                seen: set[tuple[str, str]] = set()
                for item in expanded:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("id"), str)
                        and isinstance(item.get("quote"), str)
                    ):
                        pair = (item["id"], item["quote"])
                        if pair in seen:
                            continue
                        seen.add(pair)
                    deduped.append(item)
                node[key] = deduped
            else:
                node[key] = _snap_quote_enums(value, enums_by_id)
        return node
    if isinstance(node, list):
        return [_snap_quote_enums(item, enums_by_id) for item in node]
    return node


def _strip_code_fence(content: str) -> str:
    stripped = content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return stripped


def _fill_empty_arrays(value: Any, schema: dict[str, Any]) -> Any:
    """Add required array fields an API model omitted, only where empty is valid.

    JSON mode does not enforce the schema; models often drop an empty list
    such as ``missing_parts`` of an ``answered`` result. The branch is chosen
    by its ``status`` const when present; fields with ``minItems`` >= 1 are
    never filled, so a genuinely incomplete answer still fails the schema.
    """
    if not isinstance(value, dict):
        return value
    for branch in schema.get("oneOf") or [schema]:
        if not isinstance(branch, dict):
            continue
        props = branch.get("properties") or {}
        status = (props.get("status") or {}).get("const")
        if status is not None and value.get("status") != status:
            continue
        for key in branch.get("required") or []:
            prop = props.get(key) or {}
            if key not in value and prop.get("type") == "array" and not prop.get("minItems"):
                value[key] = []
        break
    return value


def _normalize_cite_ids(node: Any) -> Any:
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "cite" and isinstance(value, list):
                normalized = []
                for item in value:
                    if isinstance(item, str):
                        clean = item.strip()
                        if clean.startswith("[") and clean.endswith("]"):
                            clean = clean[1:-1].strip()
                        normalized.append(clean)
                    else:
                        normalized.append(item)
                out[key] = normalized
            else:
                out[key] = _normalize_cite_ids(value)
        return out
    if isinstance(node, list):
        return [_normalize_cite_ids(item) for item in node]
    return node


def _strip_harmless_optional_nulls(parsed: Any) -> Any:
    """Remove empty/null optional keys that trigger false additionalProperties/minLength schema errors."""
    if not isinstance(parsed, dict):
        return parsed
    status = parsed.get("status")
    cq = parsed.get("check_question")
    if cq is None or (isinstance(cq, str) and not cq.strip()) or status == "insufficient_evidence":
        parsed.pop("check_question", None)
    ha = parsed.get("hidden_answer")
    if ha is None or (isinstance(ha, str) and not ha.strip()) or status == "insufficient_evidence":
        parsed.pop("hidden_answer", None)
    vb = parsed.get("visual_brief")
    if vb is None or (isinstance(vb, str) and not vb.strip()) or status == "insufficient_evidence":
        parsed.pop("visual_brief", None)
    if parsed.get("missing_parts") is None and status == "answered":
        parsed["missing_parts"] = []
    claims = parsed.get("claims")
    if isinstance(claims, list):
        for claim in claims:
            if not isinstance(claim, dict):
                continue
            conn = claim.get("connector")
            if conn is None or (isinstance(conn, str) and not conn.strip()):
                claim.pop("connector", None)
            if claim.get("basis") == "general":
                cite_val = claim.get("cite")
                if cite_val is None or cite_val == []:
                    claim.pop("cite", None)
                ev_val = claim.get("evidence")
                if ev_val is None or ev_val == []:
                    claim.pop("evidence", None)
    return parsed


def _normalize_response_json(content: str, schema: dict[str, Any]) -> str:
    try:
        parsed = json.loads(_strip_code_fence(content))
    except ValueError:
        return content
    parsed = _fill_empty_arrays(parsed, schema)
    parsed = _normalize_cite_ids(parsed)
    parsed = _strip_harmless_optional_nulls(parsed)
    enums_by_id: dict[str, list[str]] = {}
    _extract_quote_enums(schema, enums_by_id)
    if enums_by_id:
        parsed = _snap_quote_enums(parsed, enums_by_id)
    return json.dumps(parsed, ensure_ascii=False)


def _inject_schema_prompt(
    messages: list[dict[str, str]], schema: dict[str, Any]
) -> list[dict[str, str]]:
    instruction = _schema_instruction(schema)
    copied = [dict(m) for m in messages]
    if copied and copied[0].get("role") == "system":
        copied[0]["content"] = (
            f"{copied[0].get('content', '').rstrip()}\n\n{instruction}".strip()
        )
        return copied
    return [{"role": "system", "content": instruction}, *copied]


class _ApproxTokenCounter:
    """Character-based token counter matching count_messages for external API models."""

    identity = {"unit": "approx_tokens", "adapter": "openai-compatible-generator-1"}

    def count(self, text: str) -> int:
        if not text:
            return 0
        return max(1, (len(text) + 1) // 2)


def _validate_openrouter_provider(
    provider: str | None, *, is_openrouter: bool, label: str
) -> str | None:
    if provider is None:
        return None
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError(f"{label} must be a nonempty string")
    if not is_openrouter:
        raise ValueError("Provider routing requires an OpenRouter URL")
    return provider.strip()


def _is_fallback_eligible(exc: BaseException) -> bool:
    if isinstance(exc, (TransientGenerationError, CircuitOpenError, TimeoutError)):
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _TRANSIENT_HTTP_STATUSES
    if isinstance(exc, OSError):
        msg = str(exc)
        return msg.startswith(("HTTP 429", "HTTP 502", "HTTP 503", "HTTP 504"))
    return False


class OpenAICompatibleGenerator:
    """Adapter matching LlamaGenerator's contract against an OpenAI-compatible HTTP API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        model: str = "deepseek-chat",
        context_tokens: int = 16384,
        max_new_tokens: int = 4096,
        output_ceiling: int = 8192,
        timeout: float = 60.0,
        disable_reasoning: bool | None = None,
        openrouter_provider: str | None = None,
        fallback_model: str | None = None,
        fallback_openrouter_provider: str | None = None,
        circuit_breaker: ServingCircuitBreaker | None = None,
        fallback_circuit_breaker: ServingCircuitBreaker | None = None,
    ) -> None:
        clean_base = str(base_url).strip().rstrip("/")
        if not clean_base.startswith(("https://", "http://")):
            raise ValueError("base_url must be http or https")
        clean_base = clean_base.removesuffix("/chat/completions")
        is_openrouter = urlsplit(clean_base).hostname == "openrouter.ai"
        clean_provider = _validate_openrouter_provider(
            openrouter_provider, is_openrouter=is_openrouter, label="openrouter_provider"
        )
        clean_fallback_provider = _validate_openrouter_provider(
            fallback_openrouter_provider,
            is_openrouter=is_openrouter,
            label="fallback_openrouter_provider",
        )
        if fallback_model is not None and (
            not isinstance(fallback_model, str) or not fallback_model.strip()
        ):
            raise ValueError("fallback_model must be a nonempty string")
        clean_fallback_model = fallback_model.strip() if fallback_model is not None else None
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key is required")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model is required")
        if (
            type(context_tokens) is not int
            or type(max_new_tokens) is not int
            or context_tokens < 833
            or max_new_tokens < 64
            or max_new_tokens + 64 >= context_tokens
        ):
            raise ValueError("invalid generator context/output budget")
        if (
            type(output_ceiling) is not int
            or not max_new_tokens <= output_ceiling <= 16384
            or output_ceiling + 64 >= context_tokens
        ):
            raise ValueError("invalid generator output ceiling")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or not 0 < timeout <= 600
        ):
            raise ValueError("timeout must be in (0, 600]")

        self.base_url = clean_base
        self.is_openrouter = is_openrouter
        self.is_nvidia_nim = "integrate.api.nvidia.com" in clean_base.lower()
        self._api_key = api_key.strip()
        self.model = model.strip()
        self.openrouter_provider = clean_provider
        self.fallback_model = clean_fallback_model
        self.fallback_openrouter_provider = clean_fallback_provider
        self.context_tokens = context_tokens
        self.max_new_tokens = max_new_tokens
        self.output_ceiling = output_ceiling
        self.timeout = float(timeout)
        self.disable_reasoning = (
            is_openrouter if disable_reasoning is None else bool(disable_reasoning)
        )
        self.circuit_breaker = circuit_breaker
        self.fallback_circuit_breaker = fallback_circuit_breaker
        self.counter = _ApproxTokenCounter()
        self._default_opener = urllib.request.build_opener(_NoRedirect())
        self.opener = self._default_opener
        self._client_lock = threading.Lock()
        self._closed = False
        self._http_client = (
            httpx.Client(
                follow_redirects=False,
                trust_env=False,
                timeout=self.timeout,
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            )
            if httpx is not None
            else None
        )
        self.identity = {
            "adapter": "openai-compatible-generator-1",
            "model": self.model,
            "base_url": self.base_url,
            "context_tokens": context_tokens,
            "max_new_tokens": max_new_tokens,
            "output_ceiling": output_ceiling,
            "external_inference": True,
        }
        if self.openrouter_provider is not None:
            self.identity["openrouter_provider"] = self.openrouter_provider

    def __enter__(self) -> OpenAICompatibleGenerator:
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

    def count_messages(self, messages: list[dict[str, str]]) -> int:
        total = 4
        for message in messages:
            serialized = json.dumps(message, ensure_ascii=False)
            total += max(4, (len(serialized) + 1) // 2)
        return total

    def count_request_tokens(
        self, messages: list[dict[str, str]], schema: dict[str, Any]
    ) -> int:
        return self.count_messages(_inject_schema_prompt(messages, schema))

    def effective_max_new_tokens(self, max_new_tokens: int) -> int:
        return (
            max_new_tokens
            if max_new_tokens <= 256
            else min(max_new_tokens * 3, max(max_new_tokens, self.output_ceiling))
        )

    def generate(
        self,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
        *,
        profile: dict[str, Any] | Any = None,
        max_new_tokens: int | None = None,
        seed: int | None = None,
        timeout: float | None = None,
        retry_transient: bool = True,
        transient_attempt: int = 0,
        enable_thinking: bool = False,
    ) -> dict[str, Any]:
        """One completion. ``timeout`` caps the whole call, retries and backoff included."""
        call_deadline = None
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
                raise ValueError("invalid timeout")
            call_deadline = time.monotonic() + float(timeout)
        scope_left = remaining(current_deadline())
        if scope_left is not None:
            if scope_left <= 0:
                raise TimeoutError("generation deadline exhausted")
            scope_deadline = time.monotonic() + scope_left
            call_deadline = scope_deadline if call_deadline is None else min(call_deadline, scope_deadline)
        budget = self.max_new_tokens if max_new_tokens is None else max_new_tokens
        if type(budget) is not int or not 1 <= budget <= self.output_ceiling:
            raise ValueError("invalid max_new_tokens")
        if seed is not None and type(seed) is not int:
            raise ValueError("invalid seed")

        temperature = 0.2
        top_p: float | None = None
        presence_penalty: float | None = None
        if isinstance(profile, dict):
            prof_temp = profile.get("temperature")
            prof_top_p = profile.get("top_p")
            prof_penalty = profile.get("presence_penalty")
        elif profile is not None:
            prof_temp = getattr(profile, "temperature", None)
            prof_top_p = getattr(profile, "top_p", None)
            prof_penalty = getattr(profile, "presence_penalty", None)
        else:
            prof_temp = prof_top_p = prof_penalty = None

        if isinstance(prof_temp, (int, float)) and not isinstance(prof_temp, bool):
            temperature = float(prof_temp)
        if isinstance(prof_top_p, (int, float)) and not isinstance(prof_top_p, bool):
            top_p = float(prof_top_p)
        if isinstance(prof_penalty, (int, float)) and not isinstance(prof_penalty, bool):
            presence_penalty = float(prof_penalty)

        effective_budget = self.effective_max_new_tokens(budget)
        prompt_tokens = self.count_request_tokens(messages, schema)
        if prompt_tokens + budget > self.context_tokens:
            raise ValueError("complete chat prompt exceeds budget; truncation forbidden")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _inject_schema_prompt(messages, schema),
            "max_tokens": effective_budget,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        preferences = self._provider_preferences(self.openrouter_provider)
        if preferences is not None:
            payload["provider"] = preferences
        is_google_ai = "generativelanguage.googleapis.com" in getattr(self, "base_url", "")
        is_openrouter = "openrouter.ai" in getattr(self, "base_url", "")
        if enable_thinking:
            if getattr(self, "is_nvidia_nim", False):
                payload["chat_template_kwargs"] = {"enable_thinking": True}
            elif is_google_ai:
                payload["reasoning_effort"] = "high"
            elif is_openrouter and not self.disable_reasoning:
                payload["reasoning"] = {"enabled": True}
        elif is_google_ai:
            payload["reasoning_effort"] = "none"
        elif self.disable_reasoning and is_openrouter:
            payload["reasoning"] = {"enabled": False}
        elif getattr(self, "is_nvidia_nim", False):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if top_p is not None and 0 < top_p <= 1:
            payload["top_p"] = top_p
        if presence_penalty is not None and presence_penalty != 0 and not is_google_ai:
            payload["presence_penalty"] = presence_penalty
        if seed is not None and not is_google_ai:
            payload["seed"] = seed

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        started = time.perf_counter()
        lock = getattr(self, "_client_lock", None)
        if lock is not None:
            with lock:
                closed = getattr(self, "_closed", False)
                client = getattr(self, "_http_client", None)
        else:
            closed = getattr(self, "_closed", False)
            client = getattr(self, "_http_client", None)
        using_default_opener = self.opener is self._default_opener
        if closed and using_default_opener:
            raise OSError("generator client is closed")
        has_fallback = bool(
            (self.fallback_model is not None and self.fallback_model != self.model)
            or (
                self.fallback_openrouter_provider is not None
                and self.fallback_openrouter_provider != self.openrouter_provider
            )
        )
        stream_sink = _current_stream_sink()
        use_streaming = bool(stream_sink is not None and client is not None and using_default_opener)
        stream_content: str | None = None
        stream_finish_reason: str | None = None
        stream_usage: dict | None = None
        try:
            if use_streaming:
                stream_content, stream_finish_reason, stream_usage = self._execute_http_stream(
                    payload,
                    headers,
                    client=client,
                    breaker=self.circuit_breaker,
                    call_deadline=call_deadline,
                    sink=stream_sink,
                )
            else:
                raw = self._execute_http(
                    payload,
                    headers,
                    client=client,
                    using_default_opener=using_default_opener,
                    breaker=self.circuit_breaker,
                    call_deadline=call_deadline,
                    retry_transient=retry_transient,
                    transient_attempt=transient_attempt,
                )
        except (
            TransientGenerationError,
            CircuitOpenError,
            TimeoutError,
            OSError,
            urllib.error.HTTPError,
        ) as exc:
            if (
                not has_fallback
                or not _is_fallback_eligible(exc)
                or (call_deadline is not None and call_deadline - time.monotonic() <= 0.25)
            ):
                raise
            fb_payload = dict(payload)
            fb_payload["model"] = self.fallback_model or self.model
            fb_preferences = self._provider_preferences(self.fallback_openrouter_provider)
            if fb_preferences is not None:
                fb_payload["provider"] = fb_preferences
            else:
                fb_payload.pop("provider", None)
            if use_streaming:
                stream_content, stream_finish_reason, stream_usage = self._execute_http_stream(
                    fb_payload,
                    headers,
                    client=client,
                    breaker=self.fallback_circuit_breaker,
                    call_deadline=call_deadline,
                    sink=stream_sink,
                )
            else:
                raw = self._execute_http(
                    fb_payload,
                    headers,
                    client=client,
                    using_default_opener=using_default_opener,
                    breaker=self.fallback_circuit_breaker,
                    call_deadline=call_deadline,
                    retry_transient=False,
                    transient_attempt=transient_attempt,
                )
        seconds = time.perf_counter() - started
        if stream_content is not None:
            return {
                "text": _normalize_response_json(stream_content, schema),
                "finish_reason": stream_finish_reason,
                "usage": stream_usage,
                "seconds": seconds,
                "max_new_tokens": effective_budget,
            }
        if len(raw) > 2_000_000:
            raise ValueError("generation response byte limit")
        body = json.loads(raw)
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("missing choices in completion response")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ValueError(
                "missing message content in completion response"
                if content is None
                else "invalid message content type"
            )
        return {
            "text": _normalize_response_json(content, schema),
            "finish_reason": first.get("finish_reason"),
            "usage": body.get("usage"),
            "seconds": seconds,
            "max_new_tokens": effective_budget,
        }

    def generate_text(
        self,
        messages: list[dict[str, str]],
        *,
        max_new_tokens: int = 2048,
        temperature: float = 0.2,
        timeout: float | None = None,
        enable_thinking: bool = False,
    ) -> str:
        """Free-form plain-text completion without JSON schema tax (for multi-turn TIR reasoning)."""
        call_deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
        scope_left = remaining(current_deadline())
        if scope_left is not None:
            if scope_left <= 0:
                raise TimeoutError("generation deadline exhausted")
            scope_deadline = time.monotonic() + scope_left
            call_deadline = scope_deadline if call_deadline is None else min(call_deadline, scope_deadline)
        budget = min(int(max_new_tokens), self.output_ceiling)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": budget,
            "temperature": float(temperature),
            "stream": False,
        }
        is_google_ai = "generativelanguage.googleapis.com" in getattr(self, "base_url", "")
        is_openrouter = "openrouter.ai" in getattr(self, "base_url", "")
        if enable_thinking and is_google_ai:
            payload["max_tokens"] = max(budget, self.output_ceiling)
        if enable_thinking:
            if getattr(self, "is_nvidia_nim", False):
                payload["chat_template_kwargs"] = {"enable_thinking": True}
            elif is_google_ai:
                payload["reasoning_effort"] = "high"
            elif is_openrouter and not self.disable_reasoning:
                payload["reasoning"] = {"enabled": True}
        elif is_google_ai:
            payload["reasoning_effort"] = "none"
        elif self.disable_reasoning and is_openrouter:
            payload["reasoning"] = {"enabled": False}
        elif getattr(self, "is_nvidia_nim", False):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        lock = getattr(self, "_client_lock", None)
        if lock is not None:
            with lock:
                client = getattr(self, "_http_client", None)
        else:
            client = getattr(self, "_http_client", None)
        raw = self._execute_http(
            payload,
            headers,
            client=client,
            using_default_opener=self.opener is self._default_opener,
            breaker=getattr(self, "circuit_breaker", None),
            call_deadline=call_deadline,
            retry_transient=True,
            transient_attempt=0,
        )
        body = json.loads(raw)
        choices = body.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        text = content if isinstance(content, str) else ""
        # Fallback when thinking consumes the entire token budget on Google AI and yields empty content.
        if (
            not text.strip()
            and enable_thinking
            and is_google_ai
            and (call_deadline is None or call_deadline - time.monotonic() > 2.0)
        ):
            fb_payload = dict(payload)
            fb_payload["reasoning_effort"] = "none"
            fb_payload["max_tokens"] = budget
            fb_raw = self._execute_http(
                fb_payload,
                headers,
                client=client,
                using_default_opener=self.opener is self._default_opener,
                breaker=getattr(self, "circuit_breaker", None),
                call_deadline=call_deadline,
                retry_transient=True,
                transient_attempt=0,
            )
            fb_body = json.loads(fb_raw)
            fb_choices = fb_body.get("choices") or []
            if fb_choices and isinstance(fb_choices[0], dict):
                fb_msg = fb_choices[0].get("message") or {}
                fb_content = fb_msg.get("content")
                if isinstance(fb_content, str):
                    text = fb_content
        return text

    def _execute_http_stream(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        client: Any,
        breaker: ServingCircuitBreaker | None,
        call_deadline: float | None,
        sink: Callable[[str | None], None] | None,
    ) -> tuple[str, str | None, dict | None]:
        """Execute a streaming chat completion (SSE) and forward content deltas to *sink*."""
        if breaker is not None:
            breaker.before_call()
        stream_payload = dict(payload)
        stream_payload["stream"] = True
        stream_payload["stream_options"] = {"include_usage": True}
        data = json.dumps(stream_payload, ensure_ascii=False).encode("utf-8")
        effective_timeout = self.timeout
        if call_deadline is not None:
            left = call_deadline - time.monotonic()
            if left <= 0.1:
                raise TimeoutError("generation deadline exceeded before stream request")
            effective_timeout = min(effective_timeout, max(1.0, left))
        if sink is not None:
            try:
                sink(None)
            except Exception:
                pass
        url = f"{self.base_url}/chat/completions"
        parts: list[str] = []
        finish_reason: str | None = None
        usage: dict | None = None
        try:
            with client.stream(
                "POST", url, headers=headers, content=data, timeout=effective_timeout
            ) as resp:
                if resp.status_code != 200:
                    if breaker is not None and is_breaker_failure_status(resp.status_code):
                        breaker.record_failure()
                    if resp.status_code in _TRANSIENT_HTTP_STATUSES:
                        raise TransientGenerationError(f"HTTP {resp.status_code}")
                    raise OSError(f"HTTP {resp.status_code}")
                total_bytes = 0
                for raw_line in resp.iter_lines():
                    if not raw_line:
                        continue
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    chunk_str = line[5:].strip()
                    if chunk_str == "[DONE]":
                        break
                    total_bytes += len(chunk_str)
                    if total_bytes > 2_000_000:
                        raise ValueError("generation stream byte limit")
                    try:
                        chunk = json.loads(chunk_str)
                    except ValueError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage = chunk["usage"]
                    choices = chunk.get("choices")
                    if isinstance(choices, list) and choices:
                        c0 = choices[0]
                        if isinstance(c0, dict):
                            if c0.get("finish_reason") is not None:
                                finish_reason = c0.get("finish_reason")
                            delta = c0.get("delta")
                            if isinstance(delta, dict):
                                token = delta.get("content")
                                if isinstance(token, str) and token:
                                    parts.append(token)
                                    if sink is not None:
                                        try:
                                            sink(token)
                                        except Exception:
                                            pass
        except httpx.TimeoutException as exc:
            if breaker is not None:
                breaker.record_failure()
            raise TimeoutError(str(exc)) from exc
        except httpx.HTTPError as exc:
            if breaker is not None:
                breaker.record_failure()
            raise OSError(str(exc)) from exc
        if breaker is not None:
            breaker.record_success()
        content = "".join(parts)
        if not content:
            raise ValueError("missing message content in streaming completion response")
        return content, finish_reason, usage

    def _provider_preferences(self, pinned: str | None) -> dict[str, Any] | None:
        """OpenRouter routing for one request; None when the endpoint is not OpenRouter.

        Prompts carry students' questions and chat history, so every request,
        fallback included, refuses providers that keep prompts
        (``data_collection: deny``) and goes only to ``pinned`` when one is set.
        """
        if not getattr(self, "is_openrouter", False):
            return None
        preferences: dict[str, Any] = {"data_collection": "deny"}
        if pinned is not None:
            preferences.update({"only": [pinned], "allow_fallbacks": False})
        return preferences

    def generate_with_image(
        self,
        system: str,
        text: str,
        image: bytes,
        *,
        mime_type: str = "image/png",
        model: str | None = None,
        max_new_tokens: int = 700,
        timeout: float | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """One JSON completion over a single image (figure reading).

        On OpenRouter the image goes only to ``provider`` when given, else to the
        pinned text provider when the image model is the text model, and never to a
        provider that keeps prompts (``data_collection: deny``).

        Uses its own model name when given, never the fallback model (which may not
        read images), and no circuit breaker: a vision failure must not open the
        breaker that guards text answers. Transient HTTP statuses are retried with the
        same backoff as text generation, all within ``timeout``.
        """
        if not isinstance(image, (bytes, bytearray)) or not image:
            raise ValueError("image bytes required")
        if mime_type not in {"image/png", "image/jpeg", "image/webp"}:
            raise ValueError("unsupported image type")
        if type(max_new_tokens) is not int or not 1 <= max_new_tokens <= self.output_ceiling:
            raise ValueError("invalid max_new_tokens")
        call_deadline = None
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
                raise ValueError("invalid timeout")
            call_deadline = time.monotonic() + float(timeout)
        scope_left = remaining(current_deadline())
        if scope_left is not None:
            if scope_left <= 0:
                raise TimeoutError("generation deadline exhausted")
            scope_deadline = time.monotonic() + scope_left
            call_deadline = scope_deadline if call_deadline is None else min(call_deadline, scope_deadline)
        import base64

        data_url = f"data:{mime_type};base64,{base64.b64encode(bytes(image)).decode('ascii')}"
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": text},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
            "max_tokens": max_new_tokens,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        if getattr(self, "is_openrouter", False):
            pinned = _validate_openrouter_provider(
                provider, is_openrouter=True, label="provider"
            ) or (self.openrouter_provider if model in (None, self.model) else None)
            payload["provider"] = self._provider_preferences(pinned)
        if enable_thinking:
            if getattr(self, "is_nvidia_nim", False):
                payload["chat_template_kwargs"] = {"enable_thinking": True}
            elif not self.disable_reasoning:
                payload["reasoning"] = {"enabled": True}
        elif self.disable_reasoning:
            payload["reasoning"] = {"enabled": False}
        elif getattr(self, "is_nvidia_nim", False):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"}
        lock = getattr(self, "_client_lock", None)
        if lock is not None:
            with lock:
                closed = getattr(self, "_closed", False)
                client = getattr(self, "_http_client", None)
        else:
            closed = getattr(self, "_closed", False)
            client = getattr(self, "_http_client", None)
        using_default_opener = self.opener is self._default_opener
        if closed and using_default_opener:
            raise OSError("generator client is closed")
        started = time.perf_counter()
        raw = self._execute_http(
            payload,
            headers,
            client=client,
            using_default_opener=using_default_opener,
            breaker=None,
            call_deadline=call_deadline,
            retry_transient=True,
            transient_attempt=0,
        )
        body = json.loads(raw)
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("missing choices in completion response")
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ValueError("missing message content in completion response")
        return {
            "text": _strip_code_fence(content),
            "finish_reason": choices[0].get("finish_reason"),
            "usage": body.get("usage"),
            "seconds": time.perf_counter() - started,
            "model": payload["model"],
        }

    def _execute_http(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        client: Any,
        using_default_opener: bool,
        breaker: ServingCircuitBreaker | None,
        call_deadline: float | None,
        retry_transient: bool,
        transient_attempt: int,
    ) -> bytes:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if using_default_opener and client is not None and httpx is not None:
            raw: bytes | None = None
            last_status: int | None = None
            max_tries = (len(_RETRY_BACKOFF_SECONDS) + 1) if retry_transient else 1
            for attempt in range(max_tries):
                if breaker is not None:
                    breaker.before_call()
                delay: float | None = None
                request_timeout = self.timeout
                if call_deadline is not None:
                    request_timeout = min(self.timeout, call_deadline - time.monotonic())
                    if request_timeout <= 0:
                        raise TimeoutError("generation deadline exhausted")
                attempt_deadline = (
                    call_deadline if call_deadline is not None else (time.monotonic() + request_timeout)
                )
                try:
                    with client.stream(
                        "POST",
                        f"{self.base_url}/chat/completions",
                        content=data,
                        headers=headers,
                        timeout=request_timeout,
                    ) as resp:
                        if 300 <= resp.status_code < 400:
                            raise OSError(f"redirect blocked ({resp.status_code})")
                        if resp.status_code in _TRANSIENT_HTTP_STATUSES:
                            if not retry_transient:
                                if breaker is not None:
                                    breaker.record_failure()
                                raise TransientGenerationError(
                                    f"HTTP {resp.status_code}",
                                    retry_after=_retry_delay_seconds(resp, transient_attempt),
                                    status_code=resp.status_code,
                                )
                            if attempt < len(_RETRY_BACKOFF_SECONDS):
                                last_status = resp.status_code
                                delay = _retry_delay_seconds(resp, attempt)
                            else:
                                if breaker is not None:
                                    breaker.record_failure()
                                raise OSError(f"HTTP {resp.status_code}")
                        elif resp.status_code >= 400:
                            if breaker is not None:
                                if is_breaker_failure_status(resp.status_code):
                                    breaker.record_failure()
                                else:
                                    breaker.record_success()
                            raise OSError(f"HTTP {resp.status_code}")
                        else:
                            chunks = bytearray()
                            for chunk in resp.iter_bytes():
                                if time.monotonic() >= attempt_deadline:
                                    raise TimeoutError("generation deadline exhausted")
                                chunks.extend(chunk)
                                if len(chunks) > 2_000_000:
                                    raise ValueError("generation response byte limit")
                            raw = bytes(chunks)
                            if breaker is not None:
                                breaker.record_success()
                            break
                except CircuitOpenError:
                    raise
                except TransientGenerationError:
                    raise
                except httpx.TimeoutException as exc:
                    if breaker is not None:
                        breaker.record_failure()
                    raise TimeoutError(str(exc)) from exc
                except (httpx.HTTPError, RuntimeError) as exc:
                    if breaker is not None:
                        breaker.record_failure()
                    raise OSError(str(exc)) from exc
                if delay is not None:
                    if call_deadline is not None and time.monotonic() + delay >= call_deadline:
                        raise TimeoutError("generation deadline exhausted")
                    time.sleep(delay)
            if raw is None:
                if breaker is not None:
                    breaker.record_failure()
                raise OSError(f"HTTP {last_status or 429}")
            return raw

        if breaker is not None:
            breaker.before_call()
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=data,
            headers=headers,
            method="POST",
        )
        request_timeout = self.timeout
        if call_deadline is not None:
            request_timeout = min(self.timeout, call_deadline - time.monotonic())
            if request_timeout <= 0:
                raise TimeoutError("generation deadline exhausted")
        try:
            with self.opener.open(request, timeout=request_timeout) as response:
                raw = response.read(2_000_001)
            if breaker is not None:
                breaker.record_success()
            return raw
        except urllib.error.HTTPError as exc:
            if breaker is not None:
                if is_breaker_failure_status(exc.code):
                    breaker.record_failure()
                else:
                    breaker.record_success()
            raise
        except urllib.error.URLError as exc:
            if breaker is not None:
                breaker.record_failure()
            if isinstance(exc.reason, TimeoutError):
                raise TimeoutError(str(exc.reason)) from exc
            raise
        except (TimeoutError, OSError):
            if breaker is not None:
                breaker.record_failure()
            raise
