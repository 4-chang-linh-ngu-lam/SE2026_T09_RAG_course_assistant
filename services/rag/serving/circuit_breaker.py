"""Thread-safe circuit breaker for external serving and embedding endpoints."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


def is_breaker_failure_status(status_code: int) -> bool:
    """Return True only for server errors or rate limiting, not client 4xx/409."""
    return status_code == 429 or status_code >= 500


class CircuitOpenError(RuntimeError):
    """Raised when the circuit breaker refuses an outbound serving request."""

    def __init__(self, remaining_seconds: float):
        self.remaining_seconds = max(0.0, float(remaining_seconds))
        super().__init__(
            f"circuit breaker open; retry after {self.remaining_seconds:.1f}s"
        )


class ServingCircuitBreaker:
    """Closed/open/half-open breaker allowing a single probe after cooldown."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        if type(failure_threshold) is not int or failure_threshold < 1:
            raise ValueError("failure_threshold must be an integer >= 1")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds must be positive")
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = float(recovery_timeout_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failures

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            if self._clock() - self._opened_at < self.recovery_timeout_seconds:
                return "open"
            return "half_open"

    def before_call(self) -> None:
        """Allow the call or raise CircuitOpenError; slides window for single half-open probe."""
        with self._lock:
            if self._opened_at is None:
                return
            now = self._clock()
            elapsed = now - self._opened_at
            if elapsed < self.recovery_timeout_seconds:
                raise CircuitOpenError(self.recovery_timeout_seconds - elapsed)
            # Slide cooldown on probe entry so concurrent threads fail fast while one probe runs.
            self._opened_at = now

    def record_success(self) -> None:
        """Reset failures and close the circuit."""
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        """Record a transient backend failure and open the circuit at threshold."""
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold or self._opened_at is not None:
                self._opened_at = self._clock()

    def reset(self) -> None:
        """Restore initial closed state."""
        self.record_success()
