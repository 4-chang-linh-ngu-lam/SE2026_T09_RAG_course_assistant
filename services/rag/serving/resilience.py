"""Production resilience primitives for upstream LLM/VLM calls (NIM, etc.):
  - Bounded concurrency semaphore (backpressure -> HTTP 429)
  - 3-state Circuit Breaker (closed / open / half_open -> fast-fail 503 or fallback)
  - Automatic fallback generator & vision-to-text graceful degradation on upstream 503
"""
from __future__ import annotations

import copy
import logging
import threading
import time

LOGGER = logging.getLogger(__name__)
RESILIENCE_VERSION = "idp-serving-resilience-1"


class GeneratorOverloadedError(RuntimeError):
    """Raised when all concurrency slots are busy past acquire_timeout_seconds."""


class CircuitOpenError(RuntimeError):
    """Raised when the upstream circuit breaker is open and no fallback succeeded."""


class CircuitBreaker:
    """Thread-safe 3-state circuit breaker."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock=time.monotonic,
    ):
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds must be > 0")
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._state = "closed"
        self._consecutive_failures = 0
        self._opened_at = 0.0
        self._total_trips = 0

    def allow_request(self) -> bool:
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if (self._clock() - self._opened_at) >= self.recovery_timeout_seconds:
                    self._state = "half_open"
                    return True
                return False
            # half_open: allow probe
            return True

    def record_success(self) -> None:
        with self._lock:
            self._state = "closed"
            self._consecutive_failures = 0

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._state == "half_open" or self._consecutive_failures >= self.failure_threshold:
                if self._state != "open":
                    self._total_trips += 1
                self._state = "open"
                self._opened_at = self._clock()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "total_trips": self._total_trips,
            }


def _strip_image_blocks(messages: list[dict]) -> tuple[list[dict], bool]:
    """Remove image_url blocks from OpenAI/NIM multipart messages for text-only fallback."""
    changed = False
    cleaned = copy.deepcopy(messages)
    for msg in cleaned:
        content = msg.get("content")
        if isinstance(content, list):
            texts = [
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            if any(isinstance(b, dict) and b.get("type") == "image_url" for b in content):
                changed = True
                msg["content"] = "\n".join(t for t in texts if t).strip()
    return cleaned, changed


class ResilientGenerator:
    """Wrap an upstream generator with concurrency limits, circuit breaker, and fallback."""

    def __init__(
        self,
        primary,
        *,
        fallback=None,
        max_concurrency: int = 8,
        acquire_timeout_seconds: float = 5.0,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        degrade_vision_to_text: bool = True,
        clock=time.monotonic,
    ):
        if not callable(getattr(primary, "generate", None)):
            raise ValueError("primary generator must expose generate()")
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if acquire_timeout_seconds < 0:
            raise ValueError("acquire_timeout_seconds must be >= 0")
        self.primary = primary
        self.fallback = fallback
        self.max_concurrency = max_concurrency
        self.acquire_timeout_seconds = acquire_timeout_seconds
        self.degrade_vision_to_text = degrade_vision_to_text
        self.breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            recovery_timeout_seconds=recovery_timeout_seconds,
            clock=clock,
        )
        self._sem = threading.BoundedSemaphore(max_concurrency)
        self._stats_lock = threading.Lock()
        self._in_flight = 0
        self._total_calls = 0
        self._fallback_calls = 0
        self._vision_degradations = 0
        self._overloaded_rejects = 0

        # Mirror RagPipeline required generator attributes from primary.
        self.counter = getattr(primary, "counter", None)
        self.context_tokens = getattr(primary, "context_tokens", 16384)
        self.max_new_tokens = getattr(primary, "max_new_tokens", getattr(primary, "max_tokens", 768))
        self.identity = {
            "version": RESILIENCE_VERSION,
            "primary": copy.deepcopy(getattr(primary, "identity", {"adapter": type(primary).__name__})),
            "has_fallback": fallback is not None,
            "max_concurrency": max_concurrency,
        }

    def count_messages(self, messages) -> int:
        if callable(getattr(self.primary, "count_messages", None)):
            return self.primary.count_messages(messages)
        if self.counter is not None and callable(getattr(self.counter, "count_messages", None)):
            return self.counter.count_messages(messages)
        return sum(len(str(m.get("content", ""))) for m in messages)

    def _invoke(self, target, messages, schema, kwargs):
        if not kwargs:
            return target.generate(messages, schema)
        import inspect
        try:
            sig = inspect.signature(target.generate)
            params = sig.parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            filtered = kwargs if has_varkw else {k: v for k, v in kwargs.items() if k in params}
        except (TypeError, ValueError):
            filtered = {}
        return target.generate(messages, schema, **filtered) if filtered else target.generate(messages, schema)

    def _call_fallback(self, messages, schema, kwargs=None):
        with self._stats_lock:
            self._fallback_calls += 1
        return self._invoke(self.fallback, messages, schema, kwargs or {})

    def generate(self, messages, schema=None, **kwargs):
        acquired = self._sem.acquire(timeout=self.acquire_timeout_seconds)
        if not acquired:
            with self._stats_lock:
                self._overloaded_rejects += 1
            raise GeneratorOverloadedError("upstream generator concurrency limit reached")
        with self._stats_lock:
            self._in_flight += 1
            self._total_calls += 1
        try:
            if not self.breaker.allow_request():
                if self.fallback is not None:
                    return self._call_fallback(messages, schema, kwargs)
                raise CircuitOpenError("upstream generator circuit breaker is open")
            try:
                res = self._invoke(self.primary, messages, schema, kwargs)
                self.breaker.record_success()
                return res
            except Exception as primary_err:
                # If a multipart vision request failed (e.g. NIM vision gateway 503),
                # retry once as text-only before tripping the breaker.
                if self.degrade_vision_to_text:
                    text_msgs, had_images = _strip_image_blocks(messages)
                    if had_images:
                        try:
                            res = self._invoke(self.primary, text_msgs, schema, kwargs)
                            self.breaker.record_success()
                            with self._stats_lock:
                                self._vision_degradations += 1
                            return res
                        except Exception as degrade_err:
                            LOGGER.warning(
                                "Vision-to-text degradation retry failed (%s)",
                                type(degrade_err).__name__,
                            )
                self.breaker.record_failure()
                if self.fallback is not None:
                    return self._call_fallback(messages, schema, kwargs)
                raise primary_err
        finally:
            with self._stats_lock:
                self._in_flight -= 1
            self._sem.release()

    def health(self) -> dict:
        with self._stats_lock:
            return {
                "max_concurrency": self.max_concurrency,
                "in_flight": self._in_flight,
                "total_calls": self._total_calls,
                "fallback_calls": self._fallback_calls,
                "vision_degradations": self._vision_degradations,
                "overloaded_rejects": self._overloaded_rejects,
                "circuit_breaker": self.breaker.snapshot(),
            }
