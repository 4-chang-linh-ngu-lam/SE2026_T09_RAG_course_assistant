"""Unit tests for Tier-2 Rolling Compaction of long-horizon ConversationState."""

from __future__ import annotations

import json

from services.rag.retrieval.conversation_compaction import (
    ConversationCompactor,
    compact_and_persist_safe,
)
from services.rag.retrieval.conversation_state import (
    ConversationState,
    ConversationStateManager,
)
from services.rag.serving.state_store import (
    InMemoryTTLStateStore,
    deserialize_state,
    serialize_state,
)


class _FakeCompactionLLM:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls = 0

    def generate(self, messages, schema=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("upstream 503")
        user_payload = json.loads(messages[1]["content"])
        prev = user_payload.get("previous_compressed_memory", "")
        turns = user_payload.get("recent_turns", [])
        latest = turns[-1]["user"] if turns else ""
        merged = (prev + " | " if prev else "") + f"Đã học: {latest}"
        return {
            "finish_reason": "stop",
            "text": json.dumps(
                {
                    "compressed_memory": merged[:1400],
                    "key_concepts": ["Định luật bảo toàn năng lượng", latest[:60]],
                },
                ensure_ascii=False,
            ),
        }


def test_long_horizon_100_turn_compaction_retains_turn1_concept_within_bounds() -> None:
    compactor = ConversationCompactor(generator=None, compact_every=3, max_memory_chars=1500)
    state = ConversationState()
    for i in range(1, 101):
        q = (
            "Giải thích Định luật bảo toàn năng lượng"
            if i == 1
            else f"Hỏi về chủ đề Vật lí số {i}"
        )
        a = (
            "Năng lượng không tự sinh ra và không tự mất đi."
            if i == 1
            else f"Đáp án ngắn gọn cho chủ đề số {i}."
        )
        recent = tuple(list(state.recent_turns) + [(q, a)])[-3:]
        state = ConversationState(
            summary=a,
            entities=state.entities,
            recent_turns=recent,
            turn_count=i,
            last_query=q,
            compressed_memory=state.compressed_memory,
            compacted_turn_count=state.compacted_turn_count,
        )
        if compactor.should_compact(state):
            state = compactor.compact(state)

    assert state.turn_count == 100
    assert state.compacted_turn_count == 99
    assert len(state.recent_turns) == 3
    assert len(state.compressed_memory) <= 1500
    # Turn 1 concept is still preserved even at Turn 100!
    assert "Định luật bảo toàn năng lượng" in state.compressed_memory
    assert "Định luật bảo toàn năng lượng" in state.context_hint(include_snippets=False)


def test_llm_compactor_and_deterministic_fallback_on_503() -> None:
    state = ConversationState(
        recent_turns=(
            ("Định luật Ôm là gì?", "I = U / R."),
            ("Đơn vị của điện trở?", "Ôm (Ω)."),
            ("Ví dụ áp dụng?", "U=12V, R=4Ω => I=3A."),
        ),
        turn_count=4,
        last_query="Ví dụ áp dụng?",
    )
    llm = _FakeCompactionLLM(fail=False)
    compactor = ConversationCompactor(generator=llm, compact_every=4)
    assert compactor.should_compact(state) is True
    out = compactor.compact(state)
    assert llm.calls == 1
    assert out.compacted_turn_count == 4
    assert "Định luật bảo toàn năng lượng" in out.entities

    # Failing LLM degrades cleanly to deterministic compaction without crashing
    failing = _FakeCompactionLLM(fail=True)
    out_fb = ConversationCompactor(generator=failing, compact_every=4).compact(state)
    assert failing.calls == 1
    assert out_fb.compacted_turn_count == 4
    assert "Định luật Ôm" in out_fb.compressed_memory


def test_restrict_sources_clears_compressed_memory_fail_closed() -> None:
    mgr = ConversationStateManager(
        state=ConversationState(
            summary="Tóm tắt bài 1",
            retrieved_source_ids=("src-secret",),
            compressed_memory="Khái niệm bí mật từ src-secret",
            compacted_turn_count=8,
            turn_count=8,
        )
    )
    assert mgr.restrict_sources({"src-other"}) is False
    snap = mgr.snapshot()
    assert snap.compressed_memory == ""
    assert snap.compacted_turn_count == 0
    assert snap.summary == ""


def test_compact_and_persist_safe_merges_without_overwriting_newer_turns_or_resurrecting() -> None:
    store = InMemoryTTLStateStore()
    compactor = ConversationCompactor(generator=None, compact_every=2)
    snap_t2 = ConversationState(
        recent_turns=(("Hỏi 1", "Đáp 1"), ("Hỏi 2", "Đáp 2")),
        turn_count=2,
        last_query="Hỏi 2",
    )
    # Newer turn 3 arrived before async compaction finished
    snap_t3 = ConversationState(
        recent_turns=(("Hỏi 1", "Đáp 1"), ("Hỏi 2", "Đáp 2"), ("Hỏi 3", "Đáp 3")),
        turn_count=3,
        last_query="Hỏi 3",
    )
    store.save("t1", "u1", "c1", snap_t3)
    merged = compact_and_persist_safe(
        store, compactor, tenant_id="t1", user_id="u1", conversation_id="c1", snapshot=snap_t2
    )
    assert merged.turn_count == 3
    assert merged.last_query == "Hỏi 3"
    assert merged.compacted_turn_count == 2
    assert "Hỏi 1" in merged.compressed_memory

    # If session was deleted/cleared, async compaction must NOT resurrect it
    store.delete("t1", "u1", "c1")
    after_del = compact_and_persist_safe(
        store, compactor, tenant_id="t1", user_id="u1", conversation_id="c1", snapshot=snap_t2
    )
    assert after_del.turn_count == 0
    assert after_del.compressed_memory == ""


def test_state_store_roundtrip_and_backward_compat() -> None:
    st = ConversationState(
        summary="S",
        compressed_memory="M: Định luật 1",
        compacted_turn_count=12,
        turn_count=14,
    )
    restored = deserialize_state(serialize_state(st))
    assert restored.compressed_memory == "M: Định luật 1"
    assert restored.compacted_turn_count == 12

    # Old serialized entry without compressed_memory/compacted_turn_count
    legacy_json = json.dumps({"summary": "old", "turn_count": 3})
    legacy = deserialize_state(legacy_json)
    assert legacy.summary == "old"
    assert legacy.compressed_memory == ""
    assert legacy.compacted_turn_count == 0
