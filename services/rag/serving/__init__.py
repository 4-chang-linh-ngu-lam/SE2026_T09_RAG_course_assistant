"""Shared resilience, answer caching, and quota primitives for remote serving adapters."""

from .cache_quota import (
    AnswerCache,
    InMemoryQuotaLimiter,
    InMemoryTTLAnswerCache,
    QuotaExceededError,
    QuotaLimiter,
    RedisAnswerCache,
    RedisQuotaLimiter,
    build_answer_cache_key,
    normalize_cache_query,
)
from .circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)

__all__ = [
    "AnswerCache",
    "CircuitOpenError",
    "InMemoryQuotaLimiter",
    "InMemoryTTLAnswerCache",
    "QuotaExceededError",
    "QuotaLimiter",
    "RedisAnswerCache",
    "RedisQuotaLimiter",
    "ServingCircuitBreaker",
    "build_answer_cache_key",
    "is_breaker_failure_status",
    "normalize_cache_query",
]
