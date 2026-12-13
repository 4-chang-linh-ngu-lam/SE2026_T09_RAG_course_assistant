from __future__ import annotations

import heapq
import itertools
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from rag.generation.runtime.scheduler import (
    _CANCEL_POLL_SECONDS,
    P0_INTERACTIVE,
    P2_BACKGROUND,
    PRIORITIES,
    Lease,
    SchedulerBusy,
    SlotCancelled,
)
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from app.common.logging import error_fields, logger


class SlotLockBackend(Protocol):
    def acquire_interactive_gate(self) -> None: ...

    def release_interactive_gate(self) -> None: ...

    def is_interactive_gate_free(self) -> bool: ...

    def try_acquire_slot(self, slot_index: int) -> bool: ...

    def release_slot(self, slot_index: int) -> None: ...

    def close(self) -> None: ...


class PostgresAdvisoryLockBackend:
    """Coordinate single-slot local LLM and priority gates across OS containers via PG locks.

    All connections use ``isolation_level="AUTOCOMMIT"`` so held advisory locks stay
    ``idle`` and never hold a transaction open across slow generation calls.
    """

    GATE_KEY = 41_900_281_100
    SLOT_KEY_BASE = 41_900_281_101

    def __init__(self, engine: Engine):
        self._engine = engine
        self._lock = threading.Lock()
        self._gate_conn: Connection | None = None
        self._probe_conn: Connection | None = None
        self._slot_conns: dict[int, Connection] = {}

    def _autocommit_conn(self) -> Connection:
        return self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")

    def acquire_interactive_gate(self) -> None:
        with self._lock:
            if self._gate_conn is not None:
                return
            conn: Connection | None = None
            try:
                conn = self._autocommit_conn()
                acquired = bool(
                    conn.scalar(
                        text("SELECT pg_try_advisory_lock_shared(:k)"),
                        {"k": self.GATE_KEY},
                    )
                )
                if acquired:
                    self._gate_conn = conn
                    conn = None
            except SQLAlchemyError as exc:
                logger.warning("dependency_unready", extra=error_fields(exc))
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except SQLAlchemyError:
                        pass

    def release_interactive_gate(self) -> None:
        with self._lock:
            conn = self._gate_conn
            self._gate_conn = None
        if conn is not None:
            try:
                conn.execute(text("SELECT pg_advisory_unlock_shared(:k)"), {"k": self.GATE_KEY})
            except SQLAlchemyError as exc:
                logger.warning("dependency_unready", extra=error_fields(exc))
            finally:
                try:
                    conn.close()
                except SQLAlchemyError:
                    pass

    def is_interactive_gate_free(self) -> bool:
        with self._lock:
            if self._gate_conn is not None:
                return False
            try:
                if self._probe_conn is None or self._probe_conn.closed:
                    self._probe_conn = self._autocommit_conn()
                acquired = bool(
                    self._probe_conn.scalar(
                        text("SELECT pg_try_advisory_lock(:k)"),
                        {"k": self.GATE_KEY},
                    )
                )
                if acquired:
                    self._probe_conn.execute(
                        text("SELECT pg_advisory_unlock(:k)"),
                        {"k": self.GATE_KEY},
                    )
                    return True
                return False
            except SQLAlchemyError as exc:
                logger.warning("dependency_unready", extra=error_fields(exc))
                if self._probe_conn is not None:
                    try:
                        self._probe_conn.close()
                    except SQLAlchemyError:
                        pass
                    self._probe_conn = None
                return False

    def try_acquire_slot(self, slot_index: int) -> bool:
        key = self.SLOT_KEY_BASE + slot_index
        with self._lock:
            if slot_index in self._slot_conns:
                return False
            conn: Connection | None = None
            try:
                conn = self._autocommit_conn()
                acquired = bool(
                    conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})
                )
                if acquired:
                    self._slot_conns[slot_index] = conn
                    conn = None
                    return True
                return False
            except SQLAlchemyError as exc:
                logger.warning("dependency_unready", extra=error_fields(exc))
                return False
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except SQLAlchemyError:
                        pass

    def release_slot(self, slot_index: int) -> None:
        key = self.SLOT_KEY_BASE + slot_index
        with self._lock:
            conn = self._slot_conns.pop(slot_index, None)
        if conn is not None:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            except SQLAlchemyError as exc:
                logger.warning("dependency_unready", extra=error_fields(exc))
            finally:
                try:
                    conn.close()
                except SQLAlchemyError:
                    pass

    def close(self) -> None:
        with self._lock:
            slot_items = list(self._slot_conns.items())
            self._slot_conns.clear()
            gate_conn = self._gate_conn
            self._gate_conn = None
            probe_conn = self._probe_conn
            self._probe_conn = None
        for slot_index, conn in slot_items:
            try:
                conn.execute(
                    text("SELECT pg_advisory_unlock(:k)"),
                    {"k": self.SLOT_KEY_BASE + slot_index},
                )
            except SQLAlchemyError:
                pass
            finally:
                try:
                    conn.close()
                except SQLAlchemyError:
                    pass
        if gate_conn is not None:
            try:
                gate_conn.execute(text("SELECT pg_advisory_unlock_shared(:k)"), {"k": self.GATE_KEY})
            except SQLAlchemyError:
                pass
            finally:
                try:
                    gate_conn.close()
                except SQLAlchemyError:
                    pass
        if probe_conn is not None:
            try:
                probe_conn.close()
            except SQLAlchemyError:
                pass


class DistributedSlotScheduler:
    """Drop-in multi-process priority scheduler backed by a ``SlotLockBackend``."""

    def __init__(
        self,
        slots: int,
        backend: SlotLockBackend,
        *,
        clock=time.monotonic,
        poll_interval: float = 0.05,
    ):
        if type(slots) is not int or slots < 1:
            raise ValueError("slots must be a positive integer")
        self._slots = slots
        self._backend = backend
        self._clock = clock
        self._poll_interval = max(0.005, float(poll_interval))
        self._cond = threading.Condition()
        self._seq = itertools.count()
        self._busy = 0
        self._queue: list[tuple[int, int]] = []
        self._held_slots: set[int] = set()
        self._waits: dict[int, list[float]] = {p: [] for p in PRIORITIES}
        self._gate_lock = threading.Lock()
        self._interactive_waiters = 0

    def _enter_gate(self) -> None:
        with self._gate_lock:
            self._interactive_waiters += 1
            if self._interactive_waiters == 1:
                self._backend.acquire_interactive_gate()

    def _leave_gate(self) -> None:
        with self._gate_lock:
            if self._interactive_waiters > 0:
                self._interactive_waiters -= 1
                if self._interactive_waiters == 0:
                    self._backend.release_interactive_gate()

    def _try_acquire_any_slot(self) -> int | None:
        for candidate in range(self._slots):
            if candidate in self._held_slots:
                continue
            if self._backend.try_acquire_slot(candidate):
                self._held_slots.add(candidate)
                return candidate
        return None

    @contextmanager
    def slot(
        self, priority: int = P0_INTERACTIVE, timeout: float | None = None, *, cancelled=None
    ) -> Iterator[Lease]:
        if type(priority) is not int or priority not in PRIORITIES:
            raise ValueError("invalid priority")
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("invalid timeout")
        ticket = (priority, next(self._seq))
        started = self._clock()
        deadline = None if timeout is None else started + timeout
        entered_gate = priority < P2_BACKGROUND
        if entered_gate:
            self._enter_gate()
        acquired_slot: int | None = None
        waited = 0.0
        try:
            with self._cond:
                heapq.heappush(self._queue, ticket)
                try:
                    while True:
                        if cancelled is not None and cancelled.is_set():
                            raise SlotCancelled("slot_wait_cancelled")
                        if self._busy < self._slots and self._queue[0] == ticket:
                            gate_ok = (
                                priority < P2_BACKGROUND
                                or self._backend.is_interactive_gate_free()
                            )
                            if gate_ok:
                                acquired_slot = self._try_acquire_any_slot()
                                if acquired_slot is not None:
                                    heapq.heappop(self._queue)
                                    waited = max(0.0, self._clock() - started)
                                    self._busy += 1
                                    samples = self._waits[priority]
                                    samples.append(waited)
                                    del samples[:-1000]
                                    self._cond.notify_all()
                                    break
                        remaining = None if deadline is None else deadline - self._clock()
                        if remaining is not None and remaining <= 0:
                            raise SchedulerBusy("generator_busy")
                        if self._busy < self._slots and self._queue[0] == ticket:
                            wait_s = (
                                self._poll_interval
                                if remaining is None
                                else min(remaining, self._poll_interval)
                            )
                        else:
                            wait_s = remaining
                        if cancelled is not None:
                            wait_s = (
                                _CANCEL_POLL_SECONDS
                                if wait_s is None
                                else min(wait_s, _CANCEL_POLL_SECONDS)
                            )
                        self._cond.wait(wait_s)
                except BaseException:
                    if ticket in self._queue:
                        self._queue.remove(ticket)
                        heapq.heapify(self._queue)
                        self._cond.notify_all()
                    raise
        except BaseException:
            if acquired_slot is not None:
                try:
                    self._backend.release_slot(acquired_slot)
                finally:
                    with self._cond:
                        self._held_slots.discard(acquired_slot)
                        self._busy = max(0, self._busy - 1)
                        self._cond.notify_all()
            raise
        finally:
            if entered_gate:
                self._leave_gate()
        try:
            yield Lease(priority, waited)
        finally:
            try:
                if acquired_slot is not None:
                    self._backend.release_slot(acquired_slot)
            finally:
                with self._cond:
                    if acquired_slot is not None:
                        self._held_slots.discard(acquired_slot)
                    self._busy -= 1
                    self._cond.notify_all()

    def snapshot(self) -> dict:
        with self._cond:
            depth = {p: sum(1 for q, _ in self._queue if q == p) for p in PRIORITIES}
            p95 = {}
            for p, samples in self._waits.items():
                ordered = sorted(samples)
                p95[p] = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))] if ordered else None
            return {
                "busy": self._busy,
                "slots": self._slots,
                "waiting": depth,
                "wait_p95_seconds": p95,
            }

    def close(self) -> None:
        self._backend.close()
