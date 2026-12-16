"""Permission-scoped answer caching and atomic Lua per-tenant/per-user quota enforcement."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Protocol

_log = logging.getLogger(__name__)


def _store_errors() -> tuple[type[BaseException], ...]:
    """Errors of an unreachable or failing Redis (connection, timeout, server)."""
    try:
        from redis.exceptions import RedisError
    except ImportError:  # pragma: no cover - redis is optional for local serving.
        return (OSError,)
    return (RedisError, OSError)


_STORE_ERRORS = _store_errors()

_ATOMIC_QUOTA_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return current
"""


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
    school_id: str,
    class_id: str,
    role: str,
    query: str,
    grant_fingerprints: tuple[tuple[str, ...], ...] = (),
    tutor_config_version: str | int | None = None,
    tutor_config_digest: str = "",
    user_id: str | None = None,
    share_within_class: bool = False,
    llm_model: str = "",
    sentence_id_citations: bool = True,
    qa_judge_enabled: bool = True,
    scope_source_ids: tuple[str, ...] = (),
    prefix: str = "lumi:rag:ans",
) -> str:
    """Build a collision-resistant, strictly permission-scoped Tutor answer cache key."""
    sorted_grants = sorted(tuple(str(part) for part in entry) for entry in grant_fingerprints)
    payload = json.dumps(
        {
            "v": 2,
            "school_id": str(school_id),
            "class_id": str(class_id),
            "role": str(role),
            "user_id": "" if share_within_class else str(user_id or ""),
            "share_class": bool(share_within_class),
            "grants": sorted_grants,
            "scope": sorted(str(s) for s in scope_source_ids),
            "cfg_v": "" if tutor_config_version is None else str(tutor_config_version),
            "cfg_sha": str(tutor_config_digest),
            "model": str(llm_model),
            "sid_cite": bool(sentence_id_citations),
            "judge": bool(qa_judge_enabled),
            "q": normalize_cache_query(query),
        },
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"{prefix}:{digest}"


class AnswerCache(Protocol):
    def get(self, key: str) -> dict | None: ...
    def set(self, key: str, value: dict) -> None: ...


class InMemoryTTLAnswerCache:
    """Bounded LRU + TTL answer cache for local serving and unit tests."""

    def __init__(
        self, *, ttl_seconds: int = 1800, max_entries: int = 5000, clock=time.monotonic
    ):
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
        """Cached answer, or ``None`` on a miss, an unreadable entry or a Redis outage."""
        try:
            raw = self._redis.get(key)
        except _STORE_ERRORS:
            _log.warning("answer_cache_unavailable op=get")
            return None
        if not raw:
            return None
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            value = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def set(self, key: str, value: dict) -> None:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
        try:
            self._redis.setex(key, self.ttl_seconds, raw)
        except _STORE_ERRORS:
            _log.warning("answer_cache_unavailable op=set")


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
            self._hit(
                f"u:{tenant_id}:{user_id}:m:{minute_bucket}",
                self.user_rpm,
                "user_minute",
                sec_to_next_min,
            )
            self._hit(
                f"t:{tenant_id}:m:{minute_bucket}",
                self.tenant_rpm,
                "tenant_minute",
                sec_to_next_min,
            )
            self._hit(
                f"t:{tenant_id}:d:{day_bucket}",
                self.tenant_daily,
                "tenant_day",
                sec_to_next_day,
            )


class RedisQuotaLimiter:
    """Atomic Lua-scripted Redis per-tenant and per-user query quota limiter."""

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
        self._lua_script = (
            redis_client.register_script(_ATOMIC_QUOTA_LUA)
            if callable(getattr(redis_client, "register_script", None))
            else None
        )
        # While Redis is unreachable, quotas are still enforced per process.
        self._fallback = InMemoryQuotaLimiter(
            tenant_rpm=tenant_rpm, tenant_daily=tenant_daily, user_rpm=user_rpm, clock=clock
        )

    def _incr_atomic(self, key: str, ttl: int) -> int:
        if self._lua_script is not None:
            return int(self._lua_script(keys=[key], args=[ttl]))
        return int(self._redis.eval(_ATOMIC_QUOTA_LUA, 1, key, ttl))

    def _incr_check(self, key: str, limit: int, ttl: int, scope: str, retry_after: int) -> None:
        if limit <= 0:
            return
        count = self._incr_atomic(key, ttl)
        if count > limit:
            raise QuotaExceededError(
                f"query quota exceeded ({scope}: limit {limit})",
                scope=scope,
                limit=limit,
                retry_after_seconds=retry_after,
            )

    def check_and_consume(self, tenant_id: str, user_id: str) -> None:
        try:
            self._check_redis(tenant_id, user_id)
        except _STORE_ERRORS:
            _log.warning("quota_store_unavailable fallback=in_process")
            self._fallback.check_and_consume(tenant_id, user_id)

    def _check_redis(self, tenant_id: str, user_id: str) -> None:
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


__all__ = [
    "AnswerCache",
    "InMemoryQuotaLimiter",
    "InMemoryTTLAnswerCache",
    "QuotaExceededError",
    "QuotaLimiter",
    "RedisAnswerCache",
    "RedisQuotaLimiter",
    "build_answer_cache_key",
    "normalize_cache_query",
]
