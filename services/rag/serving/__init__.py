"""Shared resilience primitives for remote serving adapters."""

from .circuit_breaker import (
    CircuitOpenError,
    ServingCircuitBreaker,
    is_breaker_failure_status,
)

__all__ = [
    "CircuitOpenError",
    "ServingCircuitBreaker",
    "is_breaker_failure_status",
]
