"""Absolute per-operation deadline shared by every model call of one operation.

A caller (the tutor turn) opens ``deadline_scope(at)`` on its own thread. Every
``GroundedTaskPipeline.run`` on that thread, including judges and retries run
through ``RunContext.run``, then bounds slot waiting and inference by the time
left instead of a relative per-call budget. Background work never opens a
scope, so quiz jobs keep their unbounded slot wait.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

from ..contracts.errors import GenerationUnavailable

_CURRENT: ContextVar[float | None] = ContextVar("rag_generation_deadline", default=None)

# Starting a model call with less time than this left cannot finish usefully.
MIN_CALL_SECONDS = 1.0


class DeadlineExceeded(GenerationUnavailable):
    """The operation's absolute deadline passed before or during a model call."""

    def __init__(self) -> None:
        super().__init__("deadline_exceeded")


def current_deadline() -> float | None:
    return _CURRENT.get()


@contextmanager
def deadline_scope(at: float | None):
    """Bind an absolute ``time.monotonic()`` deadline for model calls on this thread."""
    if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float))):
        raise ValueError("deadline must be a monotonic timestamp")
    token = _CURRENT.set(None if at is None else float(at))
    try:
        yield
    finally:
        _CURRENT.reset(token)


def remaining(at: float | None) -> float | None:
    return None if at is None else at - time.monotonic()
