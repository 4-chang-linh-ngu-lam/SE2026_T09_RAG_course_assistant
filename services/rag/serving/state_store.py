"""Tenant- and user-scoped TTL persistence for bounded ``ConversationState``.

Supports Redis (multi-replica production) and bounded in-memory TTL storage
(local dev / tests). Private conversation keys are always scoped by
``(tenant_id, user_id, conversation_id)`` so users cannot read each other's state.
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from typing import Protocol

from ..retrieval.conversation_state import ConversationState


def _scoped_key(tenant_id: str, user_id: str, conversation_id: str, *, prefix: str = "lumi:rag:conv") -> str:
    for name, val in (("tenant_id", tenant_id), ("user_id", user_id), ("conversation_id", conversation_id)):
        if not isinstance(val, str) or not val.strip() or len(val) > 128 or ":" in val:
            raise ValueError(f"invalid {name}")
    return f"{prefix}:{tenant_id}:{user_id}:{conversation_id}"


def serialize_state(state: ConversationState) -> str:
    return json.dumps(
        {
            "summary": state.summary,
            "entities": list(state.entities),
            "task_state": state.task_state,
            "retrieved_source_ids": list(state.retrieved_source_ids),
            "retrieved_snippets": list(state.retrieved_snippets),
            "recent_turns": [list(pair) for pair in state.recent_turns],
            "turn_count": state.turn_count,
            "last_query": state.last_query,
            "compressed_memory": state.compressed_memory,
            "compacted_turn_count": state.compacted_turn_count,
        },
        ensure_ascii=False,
    )


def deserialize_state(raw: str | bytes | None) -> ConversationState:
    if not raw:
        return ConversationState()
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        if not isinstance(data, dict):
            return ConversationState()
        turns = tuple(
            (str(pair[0])[:240], str(pair[1])[:240])
            for pair in (data.get("recent_turns") or ())
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and str(pair[0]).strip()
        )[-3:]
        return ConversationState(
            summary=str(data.get("summary") or "")[:1000],
            entities=tuple(str(x)[:160] for x in (data.get("entities") or ()) if str(x).strip())[:8],
            task_state=str(data.get("task_state") or "")[:512],
            retrieved_source_ids=tuple(str(x)[:256] for x in (data.get("retrieved_source_ids") or ()) if str(x).strip())[:16],
            retrieved_snippets=tuple(str(x)[:320] for x in (data.get("retrieved_snippets") or ()) if str(x).strip())[:4],
            recent_turns=turns,
            turn_count=max(0, int(data.get("turn_count") or 0)),
            last_query=str(data.get("last_query") or "")[:8192],
            compressed_memory=str(data.get("compressed_memory") or "")[:1500],
            compacted_turn_count=max(0, int(data.get("compacted_turn_count") or 0)),
        )
    except (ValueError, TypeError, KeyError):
        # Fail-closed on corrupt cache entries: return clean empty state.
        return ConversationState()


class ConversationStateStore(Protocol):
    def load(self, tenant_id: str, user_id: str, conversation_id: str) -> ConversationState: ...
    def save(self, tenant_id: str, user_id: str, conversation_id: str, state: ConversationState) -> None: ...
    def delete(self, tenant_id: str, user_id: str, conversation_id: str) -> None: ...


class InMemoryTTLStateStore:
    """Bounded LRU + TTL in-memory store for single-process serving & tests."""

    def __init__(self, *, ttl_seconds: int = 1800, max_entries: int = 10_000, clock=time.monotonic):
        if ttl_seconds < 1 or max_entries < 1:
            raise ValueError("ttl_seconds and max_entries must be >= 1")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def load(self, tenant_id: str, user_id: str, conversation_id: str) -> ConversationState:
        key = _scoped_key(tenant_id, user_id, conversation_id)
        now = self._clock()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return ConversationState()
            expires_at, payload = entry
            if now >= expires_at:
                self._items.pop(key, None)
                return ConversationState()
            self._items.move_to_end(key)
            return deserialize_state(payload)

    def save(self, tenant_id: str, user_id: str, conversation_id: str, state: ConversationState) -> None:
        key = _scoped_key(tenant_id, user_id, conversation_id)
        payload = serialize_state(state)
        expires_at = self._clock() + self.ttl_seconds
        with self._lock:
            self._items[key] = (expires_at, payload)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def delete(self, tenant_id: str, user_id: str, conversation_id: str) -> None:
        key = _scoped_key(tenant_id, user_id, conversation_id)
        with self._lock:
            self._items.pop(key, None)

    def ping(self) -> bool:
        return True


class RedisConversationStateStore:
    """Redis-backed TTL ConversationState store for multi-replica production."""

    def __init__(self, redis_client, *, ttl_seconds: int = 1800, key_prefix: str = "lumi:rag:conv"):
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be >= 1")
        self._redis = redis_client
        self.ttl_seconds = ttl_seconds
        self.key_prefix = key_prefix

    def load(self, tenant_id: str, user_id: str, conversation_id: str) -> ConversationState:
        key = _scoped_key(tenant_id, user_id, conversation_id, prefix=self.key_prefix)
        raw = self._redis.get(key)
        return deserialize_state(raw)

    def save(self, tenant_id: str, user_id: str, conversation_id: str, state: ConversationState) -> None:
        key = _scoped_key(tenant_id, user_id, conversation_id, prefix=self.key_prefix)
        self._redis.setex(key, self.ttl_seconds, serialize_state(state))

    def delete(self, tenant_id: str, user_id: str, conversation_id: str) -> None:
        key = _scoped_key(tenant_id, user_id, conversation_id, prefix=self.key_prefix)
        self._redis.delete(key)

    def ping(self) -> bool:
        return bool(self._redis.ping())
