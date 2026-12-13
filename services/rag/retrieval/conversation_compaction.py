"""Tier-2 Rolling Compaction for bounded long-horizon conversation memory.

Compresses evicted turns into ``ConversationState.compressed_memory`` (<= 1500 chars)
so concepts introduced at Turn 1 remain recallable at Turn 100 without growing
prompt tokens linearly or persisting unbounded raw chat logs in Redis.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import replace

from .conversation_state import ConversationState

LOGGER = logging.getLogger(__name__)
CONVERSATION_COMPACTION_VERSION = "idp-rag-conversation-compaction-1"

_COMPACTION_SYSTEM = (
    "Bạn là bộ nén ký ức học tập cho gia sư AI. Hãy gộp ký ức đã nén trước đó và "
    "các lượt hội thoại gần đây thành một bản tóm tắt ngắn gọn, có cấu trúc để nhớ "
    "lâu dài trong suốt phiên học (kể cả sau 50-100 lượt). "
    "BẮT BUỘC giữ lại: (1) Các khái niệm/định lý/nhân vật/công thức đã thảo luận "
    "từ đầu phiên đến nay, (2) Những hiểu lầm của học sinh đã được đính chính, "
    "(3) Chủ đề hoặc bài tập đang làm dở. "
    "Không bịa thêm kiến thức ngoài lịch sử đã cho. Không giữ lời chào xã giao. "
    "Trả về JSON theo đúng schema. /no_think"
)

_COMPACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["compressed_memory", "key_concepts"],
    "properties": {
        "compressed_memory": {"type": "string", "minLength": 1, "maxLength": 1400},
        "key_concepts": {
            "type": "array",
            "maxItems": 8,
            "items": {"type": "string", "minLength": 1, "maxLength": 120},
        },
    },
}


def _deterministic_compact(state: ConversationState, *, max_chars: int = 1500) -> str:
    """Zero-dependency fallback compactor when no LLM generator is available or LLM fails."""
    existing_lines = [
        line.strip()
        for line in (state.compressed_memory or "").splitlines()
        if line.strip()
    ]
    seen = {line.casefold() for line in existing_lines}
    new_lines: list[str] = []
    for q, a in state.recent_turns:
        q_clean = " ".join(q.split())[:100]
        a_clean = " ".join(a.split())[:120]
        entry = f"- {q_clean} => {a_clean}"
        if entry.casefold() not in seen:
            seen.add(entry.casefold())
            new_lines.append(entry)
    combined = existing_lines + new_lines
    # Keep oldest anchor line (Turn 1 topic) + most recent lines within budget
    text = "\n".join(combined)
    if len(text) <= max_chars:
        return text
    if len(combined) <= 1:
        return text[:max_chars]
    head = combined[0]
    tail_lines: list[str] = []
    budget = max_chars - len(head) - 6  # room for "\n...\n"
    used = 0
    for line in reversed(combined[1:]):
        needed = len(line) + (1 if tail_lines else 0)
        if used + needed > budget:
            break
        tail_lines.append(line)
        used += needed
    tail_lines.reverse()
    if tail_lines:
        return f"{head}\n...\n" + "\n".join(tail_lines)
    return head[:max_chars]


class ConversationCompactor:
    """Periodically compacts rolling conversation turns into bounded long-term session memory."""

    def __init__(
        self,
        generator=None,
        *,
        compact_every: int = 3,
        max_memory_chars: int = 1500,
    ):
        if compact_every < 1:
            raise ValueError("compact_every must be >= 1")
        if not 200 <= max_memory_chars <= 1500:
            raise ValueError("max_memory_chars must be in 200..1500")
        self.generator = generator
        self.compact_every = compact_every
        self.max_memory_chars = max_memory_chars
        self.identity = {
            "version": CONVERSATION_COMPACTION_VERSION,
            "compact_every": compact_every,
            "mode": "llm_with_fallback" if generator is not None else "deterministic",
        }

    def should_compact(self, state: ConversationState) -> bool:
        if not state.recent_turns:
            return False
        return (state.turn_count - state.compacted_turn_count) >= self.compact_every

    def compact(self, state: ConversationState) -> ConversationState:
        """Return a new ConversationState with updated ``compressed_memory`` and ``compacted_turn_count``."""
        if not state.recent_turns:
            return state

        compressed = ""
        extracted_concepts: list[str] = []
        if self.generator is not None:
            payload = {
                "previous_compressed_memory": state.compressed_memory,
                "current_entities": list(state.entities),
                "recent_turns": [
                    {"user": u, "assistant": a} for u, a in state.recent_turns
                ],
                "turn_count": state.turn_count,
            }
            messages = [
                {"role": "system", "content": _COMPACTION_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ]
            try:
                raw = self.generator.generate(messages, _COMPACTION_SCHEMA)
                if isinstance(raw, dict) and raw.get("finish_reason") == "stop":
                    parsed = json.loads(raw["text"])
                    mem = str(parsed.get("compressed_memory") or "").strip()
                    if mem:
                        compressed = mem[: self.max_memory_chars]
                    concepts = parsed.get("key_concepts")
                    if isinstance(concepts, list):
                        extracted_concepts = [
                            str(c).strip()[:160]
                            for c in concepts
                            if isinstance(c, str) and str(c).strip()
                        ]
            except Exception as exc:
                LOGGER.warning(
                    "LLM conversation compaction failed (%s); falling back to deterministic compaction",
                    type(exc).__name__,
                )

        if not compressed:
            compressed = _deterministic_compact(state, max_chars=self.max_memory_chars)

        merged_entities = list(state.entities)
        for concept in extracted_concepts:
            if concept not in merged_entities:
                merged_entities.append(concept)
        # Keep most recent entities plus earliest anchor concept within the 8-item bound.
        if len(merged_entities) > 8:
            merged_entities = [merged_entities[0]] + merged_entities[-7:]

        return replace(
            state,
            compressed_memory=compressed[: self.max_memory_chars],
            compacted_turn_count=state.turn_count,
            entities=tuple(merged_entities[:8]),
        )


def compact_and_persist_safe(
    state_store,
    compactor: ConversationCompactor,
    *,
    tenant_id: str,
    user_id: str,
    conversation_id: str,
    snapshot: ConversationState,
) -> ConversationState:
    """Compact ``snapshot`` and merge ``compressed_memory`` into the latest stored state.

    Reloads from ``state_store`` before writing so concurrent newer turns are
    never overwritten by an async compaction job, and revoked/cleared state is
    never resurrected.
    """
    compacted = compactor.compact(snapshot)
    latest = state_store.load(tenant_id, user_id, conversation_id)
    # If the session was deleted or cleared (e.g. RBAC revocation), do NOT resurrect it.
    if latest.turn_count == 0 and snapshot.turn_count > 0:
        return latest
    if latest.compacted_turn_count >= compacted.compacted_turn_count:
        return latest
    merged = replace(
        latest,
        compressed_memory=compacted.compressed_memory,
        compacted_turn_count=compacted.compacted_turn_count,
    )
    state_store.save(tenant_id, user_id, conversation_id, merged)
    return merged


def schedule_async_compaction(
    state_store,
    compactor: ConversationCompactor,
    *,
    tenant_id: str,
    user_id: str,
    conversation_id: str,
    snapshot: ConversationState,
) -> threading.Thread:
    """Launch non-blocking background compaction so user query latency stays unaffected."""

    def _run() -> None:
        try:
            compact_and_persist_safe(
                state_store,
                compactor,
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
                snapshot=snapshot,
            )
        except Exception as exc:
            LOGGER.warning(
                "Async conversation compaction failed (%s)",
                type(exc).__name__,
            )

    thread = threading.Thread(
        target=_run,
        daemon=True,
        name=f"conv-compact-{conversation_id[:16]}",
    )
    thread.start()
    return thread
