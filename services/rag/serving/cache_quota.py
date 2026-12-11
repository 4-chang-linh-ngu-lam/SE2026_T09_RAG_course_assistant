"""Scoped answer caching and per-tenant/per-user quota enforcement."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Protocol


class QuotaExceededError(RuntimeError):
    """Raised when a tenant (school) or user exceeds configured query quota."""

    def __init__(self, message: str, *, scope: str, limit: int, retry_after_seconds: int):
        super().__init__(message)
        self.scope = scope
        self.limit = limit
        self.retry_after_seconds = max(1, int(retry_after_seconds))


def normalize_cache_query(query: str) -> str:
    return re.sub(r"\s+", " ", query.strip().casefold())


def build_answer_cache_key(
    *,
    tenant_id: str,
    class_id: str,
    corpus_fingerprint: str,
    authorized_document_ids: tuple[str, ...] | None,
    scope_source_ids: tuple[str, ...],
    query: str,
    prefix: str = "lumi:rag:ans",
) -> str:
    """Build a collision-resistant, strictly permission-scoped cache key."""
    payload = json.dumps(
        {
            "t": str(tenant_id),
            "c": str(class_id),
            "fp": str(corpus_fingerprint),
            "docs": sorted(str(d) for d in (authorized_document_ids or ())),
            "scope": sorted(str(s) for s in scope_source_ids),
            "q": normalize_cache_query(query),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"{prefix}:{digest}"


class AnswerCache(Protocol):
    def get(self, key: str) -> dict | None: ...
    def set(self, key: str, value: dict) -> None: ...


class InMemoryTTLAnswerCache:
    """Bounded LRU + TTL answer cache for local serving and unit tests."""

    def __init__(self, *, ttl_seconds: int = 1800, max_entries: int = 5000, clock=time.monotonic):
        if ttl_seconds < 1 or max_entries < 1:
            raise ValueError("ttl_seconds and max_entries must be >= 1")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def get(self, key: str) -> dict | None:
        now = self._clock()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires_at, raw = entry
            if now >= expires_at:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return json.loads(raw)

    def set(self, key: str, value: dict) -> None:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
        expires_at = self._clock() + self.ttl_seconds
        with self._lock:
            self._items[key] = (expires_at, raw)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)


class RedisAnswerCache:
    """Redis-backed TTL answer cache for multi-replica production serving."""

    def __init__(self, redis_client, *, ttl_seconds: int = 1800):
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be >= 1")
        self._redis = redis_client
        self.ttl_seconds = ttl_seconds

    def get(self, key: str) -> dict | None:
        raw = self._redis.get(key)
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    def set(self, key: str, value: dict) -> None:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
        self._redis.setex(key, self.ttl_seconds, raw)


class QuotaLimiter(Protocol):
    def check_and_consume(self, tenant_id: str, user_id: str) -> None: ...


class InMemoryQuotaLimiter:
    """Thread-safe fixed-window per-tenant and per-user query quota limiter."""

    def __init__(
        self,
        *,
        tenant_rpm: int = 120,
        tenant_daily: int = 5000,
        user_rpm: int = 20,
        clock=time.time,
    ):
        self.tenant_rpm = int(tenant_rpm)
        self.tenant_daily = int(tenant_daily)
        self.user_rpm = int(user_rpm)
        self._clock = clock
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}

    def _hit(self, key: str, limit: int, scope: str, retry_after: int) -> None:
        if limit <= 0:
            return
        count = self._counters.get(key, 0) + 1
        if count > limit:
            raise QuotaExceededError(
                f"query quota exceeded ({scope}: limit {limit})",
                scope=scope,
                limit=limit,
                retry_after_seconds=retry_after,
            )
        self._counters[key] = count

    def check_and_consume(self, tenant_id: str, user_id: str) -> None:
        now = int(self._clock())
        minute_bucket = now // 60
        day_bucket = now // 86400
        sec_to_next_min = max(1, 60 - (now % 60))
        sec_to_next_day = max(1, 86400 - (now % 86400))

        with self._lock:
            if len(self._counters) > 50_000:
                self._counters.clear()
            self._hit(f"u:{tenant_id}:{user_id}:m:{minute_bucket}", self.user_rpm, "user_minute", sec_to_next_min)
            self._hit(f"t:{tenant_id}:m:{minute_bucket}", self.tenant_rpm, "tenant_minute", sec_to_next_min)
            self._hit(f"t:{tenant_id}:d:{day_bucket}", self.tenant_daily, "tenant_day", sec_to_next_day)


class RedisQuotaLimiter:
    """Redis atomic fixed-window per-tenant and per-user query quota limiter."""

    def __init__(
        self,
        redis_client,
        *,
        tenant_rpm: int = 120,
        tenant_daily: int = 5000,
        user_rpm: int = 20,
        key_prefix: str = "lumi:rag:quota",
        clock=time.time,
    ):
        self._redis = redis_client
        self.tenant_rpm = int(tenant_rpm)
        self.tenant_daily = int(tenant_daily)
        self.user_rpm = int(user_rpm)
        self.key_prefix = key_prefix
        self._clock = clock

    def _incr_check(self, key: str, limit: int, ttl: int, scope: str, retry_after: int) -> None:
        if limit <= 0:
            return
        count = int(self._redis.incr(key))
        if count == 1:
            self._redis.expire(key, ttl)
        if count > limit:
            raise QuotaExceededError(
                f"query quota exceeded ({scope}: limit {limit})",
                scope=scope,
                limit=limit,
                retry_after_seconds=retry_after,
            )

    def check_and_consume(self, tenant_id: str, user_id: str) -> None:
        now = int(self._clock())
        minute_bucket = now // 60
        day_bucket = now // 86400
        sec_to_next_min = max(1, 60 - (now % 60))
        sec_to_next_day = max(1, 86400 - (now % 86400))

        self._incr_check(
            f"{self.key_prefix}:u:{tenant_id}:{user_id}:m:{minute_bucket}",
            self.user_rpm,
            120,
            "user_minute",
            sec_to_next_min,
        )
        self._incr_check(
            f"{self.key_prefix}:t:{tenant_id}:m:{minute_bucket}",
            self.tenant_rpm,
            120,
            "tenant_minute",
            sec_to_next_min,
        )
        self._incr_check(
            f"{self.key_prefix}:t:{tenant_id}:d:{day_bucket}",
            self.tenant_daily,
            90_000,
            "tenant_day",
            sec_to_next_day,
        )
