"""Wave 4 AI Tutor tests: async Postgres memory compaction & zero-leak grant revocation canary."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from rag.generation.pipeline import TaskResult
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.provenance import generation_record, sha256_json
from rag.generation.tasks.qa.compact import VERSION as COMPACT_VERSION
from rag.generation.tasks.qa.compact import deterministic_compact_memory

from app.background_worker import run_compaction_step
from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.compaction import (
    compact_conversation_with_scope,
    mark_memory_dirty,
    maybe_schedule_compaction_on_finish,
    memory_is_valid,
    read_valid_memory_or_mark_dirty,
)
from app.modules.tutor.models import (
    Conversation,
    Message,
    MessageRole,
    MessageStatus,
    TutorMode,
)
from app.runtime.models import GenerationProvenance
from app.runtime.rag_runtime import RagRuntime

SCHOOL_ID = uuid4()
CLASS_ID = uuid4()
USER_ID = uuid4()
CANARY = "CANARY_SECRET_ION_991"


def _prov_stub(task: str, version: str) -> dict:
    return generation_record(
        task=task,
        task_version=version,
        schema={"type": "object"},
        messages=[{"role": "user", "content": "stub"}],
        evidence_fingerprint={"evidence_sha256": sha256_json(["mem"])},
        generator_identity={"adapter": "test", "model_sha256": "f" * 64},
        sampling={"seed": 1, "temperature": 0.0},
        max_new_tokens=200,
        attempt=1,
        raw={"text": "{}", "seconds": 0.1, "finish_reason": "stop", "usage": {}},
        outcome="ok",
    )


def _rendered_source_reply(text: str, source_id: str) -> dict:
    return {
        "status": "answered",
        "notice": None,
        "claims": [
            {
                "text": text,
                "basis": "source",
                "citations": [
                    {
                        "source_id": source_id,
                        "quote": text,
                        "source_spans": [
                            {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": 1}
                        ],
                    }
                ],
            }
        ],
        "missing_parts": [],
        "_required_sources": [source_id],
    }


def test_compaction_canary_revocation_never_leaks_and_rebuilds_cleanly(
    sqlite_db, tmp_path, monkeypatch, caplog
):
    doc_a_id, ver_a_id = uuid4(), uuid4()
    doc_b_id, ver_b_id = uuid4(), uuid4()
    sid_a, sid_b = str(ver_a_id), str(ver_b_id)
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv = Conversation(
            id=conv_id,
            user_id=USER_ID,
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            title="Hóa 10 dài hạn",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conv)
        session.flush()
        # Turns 1-2 cite Doc A containing CANARY secret.
        for turn_idx in range(2):
            base = t0 + timedelta(minutes=turn_idx)
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu hỏi A{turn_idx}: Cho em biết chi tiết phần A{turn_idx}.",
                    created_at=base,
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(
                        f"Định nghĩa {CANARY} nằm trong tài liệu A phần {turn_idx}.", sid_a
                    ),
                    created_at=base + timedelta(seconds=5),
                )
            )
        # Turns 3-7 cite Doc B (total 14 completed messages >= 12).
        for turn_idx in range(2, 7):
            base = t0 + timedelta(minutes=turn_idx)
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu hỏi B{turn_idx}: Giải thích liên kết cộng hóa trị phần {turn_idx}.",
                    created_at=base,
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(
                        f"Liên kết cộng hóa trị dùng chung electron phần {turn_idx}.", sid_b
                    ),
                    created_at=base + timedelta(seconds=5),
                )
            )
        session.flush()
        assert maybe_schedule_compaction_on_finish(session, conv, min_messages=12, every_messages=6)

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    def fake_compact_run(spec, task_in, _ev, **_kw):
        assert spec.name == "qa.compact_memory"
        turns_txt = " | ".join(t["content"] for t in task_in["turns"])
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "summary": f"Tóm tắt phiên học: {turns_txt[:800]}",
                "key_concepts": ["Liên kết cộng hóa trị"],
                "open_topic": "Liên kết cộng hóa trị",
            },
            provenance=[_prov_stub("qa.compact_memory", COMPACT_VERSION)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_compact_run))

    grant_a = ActiveGrant(document_id=doc_a_id, document_version_id=ver_a_id, source_id=sid_a)
    grant_b = ActiveGrant(document_id=doc_b_id, document_version_id=ver_b_id, source_id=sid_b)

    # Step 1: Compact while both Doc A and Doc B are granted.
    async def grants_both(_cid, _sid, _corr):
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_a, grant_b))

    count1 = asyncio.run(
        run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_both), "c1")
    )
    assert count1 == 1

    with sqlite_db.SessionLocal() as session:
        conv_after = session.get(Conversation, conv_id)
        mem1 = dict(conv_after.memory_state_json or {})
        prov_rows = session.query(GenerationProvenance).all()
    assert mem1["dirty"] is False
    assert set(mem1["basis_version_ids"]) == {sid_a, sid_b}
    assert CANARY in mem1["summary"]
    assert any(r.task_name == "qa.compact_memory" and r.task_version == COMPACT_VERSION for r in prov_rows)

    # Step 2: Revoke Doc A! Reading memory must fail closed AND mark dirty=True.
    with sqlite_db.SessionLocal.begin() as session:
        conv_rev = session.get(Conversation, conv_id)
        loaded = read_valid_memory_or_mark_dirty(conv_rev, frozenset({sid_b}))
        assert loaded is None
        assert conv_rev.memory_state_json["dirty"] is True

    assert memory_is_valid(mem1, frozenset({sid_b})) is False

    # Step 3: Even if stale mem1 were passed directly to _generate_turn under scope_only_B,
    # CANARY must NEVER appear in any LLM prompt, answer output, or logs.
    scope_only_b = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_b,))
    seen_prompts: list[dict] = []

    def fake_tutor_run(spec, task_in, _ev, **_kw):
        seen_prompts.append({"spec": spec.name, **task_in})
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Liên kết cộng hóa trị là gì?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": False,
                },
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [{"text": "Liên kết cộng hóa trị dùng chung cặp electron.", "basis": "general", "evidence": []}],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_tutor_run))
    with caplog.at_level(logging.DEBUG):
        turn_res = generation._generate_turn(
            "câu này nghĩa là sao?",
            TutorMode.QUICK_QA,
            None,
            scope_only_b,
            Event(),
            [{"role": "user", "content": "Liên kết cộng hóa trị phần 6"}],
            runtime=runtime,
            database=sqlite_db,
            config=TutorConfig(allow_general_knowledge=True),
            grade=10,
            operation="ASK",
            conversation_memory=mem1,
            deadline=time.monotonic() + 25.0,
        )
    assert CANARY not in str(seen_prompts)
    assert CANARY not in str(turn_res.rendered)
    assert CANARY not in caplog.text

    # Step 4: Worker compaction under 503 fails closed without altering dirty state,
    # then rebuilds cleanly under grants_only_b with ZERO canary leakage.
    async def grants_503(_cid, _sid, _corr):
        raise AppError(503)

    assert (
        asyncio.run(
            run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_503), "c503")
        )
        == 0
    )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_compact_run))

    async def grants_only_b(_cid, _sid, _corr):
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_b,))

    count2 = asyncio.run(
        run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_only_b), "c2")
    )
    assert count2 == 1

    with sqlite_db.SessionLocal() as session:
        rebuilt = session.get(Conversation, conv_id).memory_state_json
    assert rebuilt["dirty"] is False
    assert rebuilt["basis_version_ids"] == [sid_b]
    assert CANARY not in rebuilt["summary"]


def test_long_horizon_rolling_compaction_over_90_messages(sqlite_db, tmp_path, monkeypatch):
    doc_a_id, ver_a_id = uuid4(), uuid4()
    doc_b_id, ver_b_id = uuid4(), uuid4()
    sid_a, sid_b = str(ver_a_id), str(ver_b_id)
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv = Conversation(
            id=conv_id,
            user_id=USER_ID,
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            title="Luyện tập 94 tin nhắn",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conv)
        session.flush()
        for turn_idx in range(7):
            base = t0 + timedelta(minutes=turn_idx)
            sid = sid_a if turn_idx == 0 else sid_b
            tag = "CANARY_ROLL_A" if turn_idx == 0 else f"Chủ đề B{turn_idx}"
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu hỏi {turn_idx}: Giải thích {tag}.",
                    created_at=base,
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(f"Trả lời {tag}.", sid),
                    created_at=base + timedelta(seconds=5),
                )
            )
        session.flush()
        assert maybe_schedule_compaction_on_finish(session, conv, min_messages=12, every_messages=6)

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    compact_calls: list[dict] = []

    def rolling_compact_run(spec, task_in, _ev, **_kw):
        assert spec.name == "qa.compact_memory"
        compact_calls.append(dict(task_in))
        det = deterministic_compact_memory(
            task_in["turns"],
            prior_summary=task_in.get("prior_summary") or "",
            prior_key_concepts=task_in.get("prior_key_concepts") or (),
        )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "summary": det["summary"],
                "key_concepts": ["Liên kết ion"],
                "open_topic": det["open_topic"],
            },
            provenance=[_prov_stub("qa.compact_memory", COMPACT_VERSION)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=rolling_compact_run))
    grant_a = ActiveGrant(document_id=doc_a_id, document_version_id=ver_a_id, source_id=sid_a)
    grant_b = ActiveGrant(document_id=doc_b_id, document_version_id=ver_b_id, source_id=sid_b)

    async def grants_both(_cid, _sid, _corr):
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_a, grant_b))

    assert (
        asyncio.run(
            run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_both), "r1")
        )
        == 1
    )

    # Append 80 more messages (40 turns -> total 94 messages > 80-message ceiling).
    with sqlite_db.SessionLocal.begin() as session:
        conv_row = session.get(Conversation, conv_id)
        for turn_idx in range(7, 47):
            base = t0 + timedelta(minutes=turn_idx)
            topic = "TURN_94_TOPIC" if turn_idx == 46 else f"Phần mở rộng {turn_idx}"
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu hỏi {turn_idx}: {topic}.",
                    created_at=base,
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(f"Kiến thức {topic}.", sid_b),
                    created_at=base + timedelta(seconds=5),
                )
            )
        session.flush()
        assert maybe_schedule_compaction_on_finish(
            session, conv_row, min_messages=12, every_messages=6
        )

    assert (
        asyncio.run(
            run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_both), "r2")
        )
        == 1
    )
    with sqlite_db.SessionLocal() as session:
        mem2 = dict(session.get(Conversation, conv_id).memory_state_json or {})
    assert mem2["dirty"] is False
    assert mem2["compacted_message_count"] == 94
    assert mem2.get("last_message_id")
    assert set(mem2["basis_version_ids"]) == {sid_a, sid_b}
    assert compact_calls[1]["prior_summary"]
    assert "CANARY_ROLL_A" in mem2["summary"]
    assert "TURN_94_TOPIC" in mem2["summary"]

    # Revoke Doc A -> must force full rebuild (prior_summary == "") yet retain TURN_94_TOPIC.
    with sqlite_db.SessionLocal.begin() as session:
        conv_rev = session.get(Conversation, conv_id)
        assert read_valid_memory_or_mark_dirty(conv_rev, frozenset({sid_b})) is None
        assert conv_rev.memory_state_json["dirty"] is True

    async def grants_only_b(_cid, _sid, _corr):
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_b,))

    assert (
        asyncio.run(
            run_compaction_step(
                sqlite_db, runtime, SimpleNamespace(active_grants=grants_only_b), "r3"
            )
        )
        == 1
    )
    with sqlite_db.SessionLocal() as session:
        mem3 = dict(session.get(Conversation, conv_id).memory_state_json or {})
    assert compact_calls[2]["prior_summary"] == ""
    assert mem3["dirty"] is False
    assert mem3["basis_version_ids"] == [sid_b]
    assert "CANARY_ROLL_A" not in mem3["summary"]
    assert "TURN_94_TOPIC" in mem3["summary"]


def test_full_revocation_empty_memory_does_not_re_dirty_loop(sqlite_db, tmp_path):
    ver_a_id = uuid4()
    sid_a = str(ver_a_id)
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv = Conversation(
            id=conv_id,
            user_id=USER_ID,
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            title="Revoke all",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conv)
        session.flush()
        for idx in range(6):
            base = t0 + timedelta(minutes=idx)
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu A{idx}",
                    created_at=base,
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(f"Nội dung A{idx}", sid_a),
                    created_at=base + timedelta(seconds=5),
                )
            )
        session.flush()
        assert maybe_schedule_compaction_on_finish(session, conv, min_messages=12, every_messages=6)

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    async def grants_empty(_cid, _sid, _corr):
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=())

    assert (
        asyncio.run(
            run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=grants_empty), "e1")
        )
        == 1
    )
    with sqlite_db.SessionLocal.begin() as session:
        conv_after = session.get(Conversation, conv_id)
        assert conv_after.memory_state_json["summary"] == ""
        assert conv_after.memory_state_json["basis_version_ids"] == []
        assert conv_after.memory_state_json["dirty"] is False
        loaded = read_valid_memory_or_mark_dirty(conv_after, frozenset())
        assert loaded is None
        assert conv_after.memory_state_json["dirty"] is False


def test_active_memory_bypasses_answer_cache_and_gates_condense_before_model(
    sqlite_db, tmp_path, monkeypatch
):
    doc_b_id, ver_b_id = uuid4(), uuid4()
    sid_b = str(ver_b_id)
    grant_b = ActiveGrant(document_id=doc_b_id, document_version_id=ver_b_id, source_id=sid_b)
    scope_b = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_b,))
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    cache_calls: list[str] = []

    class _RecordingCache:
        def get(self, key):
            cache_calls.append(f"get:{key}")

        def set(self, key, _val):
            cache_calls.append(f"set:{key}")

    monkeypatch.setattr(runtime, "answer_cache", lambda: _RecordingCache())
    monkeypatch.setattr(generation, "active_corpora", lambda *_a, **_kw: [])

    events: list[str] = []

    def fake_run(spec, _task_in, _ev, **_kw):
        events.append(f"llm:{spec.name}")
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Liên kết ion là gì?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": False,
                },
            )
        if spec.name == "qa.expand_query":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={"queries": []},
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [{"text": "Liên kết ion hình thành do lực hút tĩnh điện.", "basis": "general", "evidence": []}],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    valid_mem = {
        "version": 1,
        "summary": "Học sinh vừa xem phần liên kết ion.",
        "key_concepts": ["Liên kết ion"],
        "open_topic": "Liên kết ion",
        "basis_version_ids": [sid_b],
        "dirty": False,
    }

    def allow_reauth():
        events.append("reauth")

    generation._generate_turn(
        "Trình bày khái niệm chi tiết về liên kết ion.",
        TutorMode.QUICK_QA,
        None,
        scope_b,
        Event(),
        [{"role": "user", "content": "Liên kết cộng hóa trị"}],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=False),
        grade=10,
        operation="ASK",
        conversation_memory=valid_mem,
        reauthorize=allow_reauth,
        deadline=time.monotonic() + 25.0,
    )
    assert cache_calls == []

    events.clear()
    generation._generate_turn(
        "nói rõ hơn về phần này đi?",
        TutorMode.QUICK_QA,
        None,
        scope_b,
        Event(),
        [{"role": "user", "content": "Liên kết ion"}],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=True),
        grade=10,
        operation="ASK",
        conversation_memory=valid_mem,
        reauthorize=allow_reauth,
        deadline=time.monotonic() + 25.0,
    )
    assert cache_calls == []
    assert events[:2] == ["reauth", "llm:qa.condense"]
    assert events.count("reauth") >= 2

    # If reauthorize fails with 403 right before qa.condense, pipeline.run must NOT be called.
    events.clear()

    def deny_reauth():
        events.append("reauth_deny")
        raise AppError(403)

    with pytest.raises(AppError) as exc_info:
        generation._generate_turn(
            "nói rõ hơn về phần này đi?",
            TutorMode.QUICK_QA,
            None,
            scope_b,
            Event(),
            [{"role": "user", "content": "Liên kết ion"}],
            runtime=runtime,
            database=sqlite_db,
            config=TutorConfig(allow_general_knowledge=True),
            grade=10,
            operation="ASK",
            conversation_memory=valid_mem,
            reauthorize=deny_reauth,
            deadline=time.monotonic() + 25.0,
        )
    assert exc_info.value.status_code == 403
    assert events == ["reauth_deny"]


def test_run_compaction_step_isolates_per_conversation_errors(sqlite_db, tmp_path):
    doc_b_id, ver_b_id = uuid4(), uuid4()
    sid_b = str(ver_b_id)
    grant_b = ActiveGrant(document_id=doc_b_id, document_version_id=ver_b_id, source_id=sid_b)
    err_class_id, ok_class_id = uuid4(), uuid4()
    conv_err_id, conv_ok_id = uuid4(), uuid4()
    t0 = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv_ok = Conversation(
            id=conv_ok_id,
            user_id=USER_ID,
            class_id=ok_class_id,
            school_id=SCHOOL_ID,
            title="OK conv",
            default_mode=TutorMode.QUICK_QA,
            memory_state_json={"version": 1, "dirty": True, "basis_version_ids": []},
            updated_at=t0,
        )
        conv_err = Conversation(
            id=conv_err_id,
            user_id=USER_ID,
            class_id=err_class_id,
            school_id=SCHOOL_ID,
            title="Missing class conv",
            default_mode=TutorMode.QUICK_QA,
            memory_state_json={"version": 1, "dirty": True, "basis_version_ids": []},
            updated_at=t0 + timedelta(minutes=1),
        )
        session.add_all([conv_ok, conv_err])
        session.flush()
        for cid in (conv_ok_id, conv_err_id):
            session.add_all(
                [
                    Message(
                        conversation_id=cid,
                        role=MessageRole.USER,
                        mode=TutorMode.QUICK_QA,
                        status=MessageStatus.COMPLETED,
                        content="Liên kết hóa học là gì?",
                        created_at=t0,
                    ),
                    Message(
                        conversation_id=cid,
                        role=MessageRole.ASSISTANT,
                        mode=TutorMode.QUICK_QA,
                        status=MessageStatus.COMPLETED,
                        rendered_payload_json=_rendered_source_reply("Giải thích liên kết.", sid_b),
                        created_at=t0 + timedelta(seconds=5),
                    ),
                ]
            )

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    async def partial_grants(cid, _sid, _corr):
        if cid == err_class_id:
            raise AppError(404)
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=cid, grants=(grant_b,))

    count = asyncio.run(
        run_compaction_step(
            sqlite_db,
            runtime,
            SimpleNamespace(active_grants=partial_grants),
            "iso-1",
            limit=5,
        )
    )
    assert count == 1
    with sqlite_db.SessionLocal() as session:
        assert session.get(Conversation, conv_ok_id).memory_state_json["dirty"] is False
        assert session.get(Conversation, conv_err_id).memory_state_json["dirty"] is True


def test_compaction_aborts_when_grant_revoked_mid_llm_call(sqlite_db, tmp_path, monkeypatch):
    doc_a_id, ver_a_id = uuid4(), uuid4()
    sid_a = str(ver_a_id)
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv = Conversation(
            id=conv_id,
            school_id=SCHOOL_ID,
            class_id=CLASS_ID,
            user_id=USER_ID,
            title="Hóa 10 thu hồi giữa compaction",
            default_mode=TutorMode.QUICK_QA,
            memory_state_json={"dirty": True, "revision": 1},
        )
        session.add(conv)
        session.flush()
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Giải thích quy tắc canary.",
                created_at=t0,
            )
        )
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                rendered_payload_json=_rendered_source_reply(f"Nội dung {CANARY}", sid_a),
                created_at=t0 + timedelta(seconds=5),
            )
        )

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    def fake_compact_run(spec, task_in, _ev, **_kw):
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "summary": f"Tóm tắt chứa {CANARY}",
                "key_concepts": ["Canary"],
                "open_topic": "Canary",
            },
            provenance=[_prov_stub("qa.compact_memory", COMPACT_VERSION)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_compact_run))

    grant_a = ActiveGrant(document_id=doc_a_id, document_version_id=ver_a_id, source_id=sid_a)
    calls = {"n": 0}

    async def revoke_mid_flight(_cid, _sid, _corr):
        calls["n"] += 1
        if calls["n"] == 1:
            return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_a,))
        return GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=())

    count = asyncio.run(
        run_compaction_step(sqlite_db, runtime, SimpleNamespace(active_grants=revoke_mid_flight), "rev-mid")
    )
    assert count == 0
    assert calls["n"] == 2
    with sqlite_db.SessionLocal() as session:
        mem = session.get(Conversation, conv_id).memory_state_json
        assert mem["dirty"] is True
        assert mem["revision"] == 2
        assert CANARY not in str(mem.get("summary") or "")


def test_compaction_cas_does_not_overwrite_concurrent_mark_memory_dirty(
    sqlite_db, tmp_path, monkeypatch
):
    _doc_a_id, ver_a_id = uuid4(), uuid4()
    sid_a = str(ver_a_id)
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        conv = Conversation(
            id=conv_id,
            school_id=SCHOOL_ID,
            class_id=CLASS_ID,
            user_id=USER_ID,
            title="Hóa 10 CAS compaction",
            default_mode=TutorMode.QUICK_QA,
            memory_state_json={"dirty": True, "revision": 2},
        )
        session.add(conv)
        session.flush()
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Câu hỏi trước khi dirty đồng thời.",
                created_at=t0,
            )
        )
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                rendered_payload_json=_rendered_source_reply(f"Dữ liệu {CANARY}", sid_a),
                created_at=t0 + timedelta(seconds=5),
            )
        )

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    def fake_compact_run(spec, task_in, _ev, **_kw):
        # Concurrent reader notices revocation and marks dirty=True while LLM call is running.
        with sqlite_db.SessionLocal.begin() as concurrent_session:
            concurrent_conv = concurrent_session.get(Conversation, conv_id)
            mark_memory_dirty(concurrent_conv)
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "summary": "Tóm tắt cũ không được phép ghi đè",
                "key_concepts": ["CAS"],
                "open_topic": "CAS",
            },
            provenance=[_prov_stub("qa.compact_memory", COMPACT_VERSION)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_compact_run))

    updated = compact_conversation_with_scope(sqlite_db, runtime, conv_id, frozenset({sid_a}))
    assert updated is False
    with sqlite_db.SessionLocal() as session:
        mem = session.get(Conversation, conv_id).memory_state_json
        assert mem["dirty"] is True
        assert mem["revision"] == 3
        assert mem.get("summary") is None


def test_conversation_recap_classifier_distinguishes_session_recap_from_doc_summary():
    from app.modules.tutor.routing import _is_conversation_recap_question

    # Positive session-recap queries (accented & unaccented)
    assert _is_conversation_recap_question(
        "Từ đầu buổi đến giờ mình đã trao đổi những nội dung nào ở cả hai tài liệu?"
    )
    assert _is_conversation_recap_question("tu dau buoi den gio minh da trao doi nhung noi dung nao?")
    assert _is_conversation_recap_question("Nãy giờ mình đã học những gì rồi?")
    assert _is_conversation_recap_question("Tóm tắt lại buổi học hôm nay giúp mình nhé")
    assert _is_conversation_recap_question("Nhắc lại các chủ đề chúng ta đã thảo luận trong phiên học này")

    # Negative queries: document summaries, concrete exercises, or specific concept lookups
    assert not _is_conversation_recap_question("Tóm tắt cả hai tài liệu")
    assert not _is_conversation_recap_question("Tóm tắt chương 1 sách giáo khoa toán lớp 10")
    assert not _is_conversation_recap_question("Giải phương trình y' = -ky với y(0) = 10")
    assert not _is_conversation_recap_question("Định nghĩa hàm số và biến số là gì?")


def test_generate_turn_conversation_recap_uses_memory_and_enforces_revocation_fail_closed(
    sqlite_db, tmp_path, monkeypatch
):
    from threading import Event

    from rag.generation.policy.config import TutorConfig
    from rag.generation.tasks.qa.render import RECAP_LABEL

    from app.modules.tutor.generation import generate_turn
    from app.modules.tutor.service import project_history_message

    doc_a_id, ver_a_id = uuid4(), uuid4()
    doc_b_id, ver_b_id = uuid4(), uuid4()
    sid_a, sid_b = str(ver_a_id), str(ver_b_id)
    grant_a = ActiveGrant(document_id=doc_a_id, document_version_id=ver_a_id, source_id=sid_a)
    grant_b = ActiveGrant(document_id=doc_b_id, document_version_id=ver_b_id, source_id=sid_b)
    scope = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=(grant_a, grant_b))

    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    called_specs: list[str] = []
    reauth_calls = 0

    def fake_reauth() -> GrantSnapshot:
        nonlocal reauth_calls
        reauth_calls += 1
        return scope

    def fake_run(spec, task_in, evidence, **_kw):
        called_specs.append(spec.name)
        assert spec.name == "qa.recap"
        assert evidence == []
        assert "hàm số" in task_in["memory_summary"].casefold()
        assert any("Euler" in t["content"] for t in task_in["recent_turns"])
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "claims": [
                    {"text": "**Sách giáo khoa Toán 10**: Định nghĩa hàm số, biến số và Ví dụ 1."},
                    {"text": "**Phương trình vi phân**: Phóng xạ, làm nguội Newton, Logistic, Lotka-Volterra và Euler."},
                ]
            },
            provenance=[_prov_stub("qa.recap", "qa-recap-1")],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))

    res = generate_turn(
        "Từ đầu buổi đến giờ mình đã trao đổi những nội dung nào ở cả hai tài liệu?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        history=[
            {"role": "user", "content": "So sánh nhanh ưu nhược điểm của Euler hiển và Euler ẩn?"},
            {"role": "assistant", "content": "Euler hiển nhanh nhưng kém ổn định; Euler ẩn ổn định hơn."},
        ],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=False),
        grade=10,
        operation="ASK",
        conversation_memory={
            "dirty": False,
            "summary": "Buổi học đã trao đổi định nghĩa hàm số (Toán 10), phóng xạ, làm nguội Newton, Logistic và Lotka-Volterra.",
            "key_concepts": ["Hàm số", "Phóng xạ", "Newton", "Logistic", "Lotka-Volterra"],
            "open_topic": "Euler hiển và Euler ẩn",
            "basis_version_ids": [sid_a],
        },
        history_source_ids=frozenset({sid_b}),
        reauthorize=fake_reauth,
        canonical_records={
            ver_a_id: [{"document_name": "sách giáo khoa toán lớp 10"}],
            ver_b_id: [{"document_name": "phương trình vi phân"}],
        },
    )

    assert called_specs == ["qa.recap"]
    assert reauth_calls == 1
    assert res.rendered["status"] == "answered"
    assert res.rendered["missing_parts"] == []
    assert set(res.rendered["_required_sources"]) == {sid_a, sid_b}
    assert all(c["label"] == RECAP_LABEL for c in res.rendered["claims"])

    # Storing and projecting under full grants shows the recap; revoking sid_a hides it fail-closed.
    msg = Message(
        id=uuid4(),
        conversation_id=uuid4(),
        role=MessageRole.ASSISTANT,
        mode=TutorMode.QUICK_QA,
        status=MessageStatus.COMPLETED,
        rendered_payload_json=dict(res.rendered),
        created_at=datetime(2026, 12, 14, 6, 0, tzinfo=UTC),
    )
    projected_ok = project_history_message(msg, frozenset({sid_a, sid_b}))
    assert projected_ok.rendered["status"] == "answered"
    assert len(projected_ok.rendered["claims"]) == 2

    projected_revoked = project_history_message(msg, frozenset({sid_b}))
    assert projected_revoked.rendered["status"] == "source_access_revoked"
    assert projected_revoked.rendered["claims"] == []


def test_compaction_skips_insufficient_evidence_and_recap_turns(sqlite_db):
    from rag.generation.tasks.qa.render import RECAP_LABEL

    from app.modules.tutor.compaction import collect_compaction_snapshot

    sid_a = str(uuid4())
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 6, 10, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            Conversation(
                id=conv_id,
                school_id=SCHOOL_ID,
                class_id=CLASS_ID,
                user_id=USER_ID,
                title="Kiểm tra lọc ký ức",
                default_mode=TutorMode.QUICK_QA,
            )
        )
        session.flush()
        session.add_all(
            [
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content="Hàm số là gì?",
                    created_at=t0,
                ),
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply("Hàm số là quy tắc tương ứng duy nhất.", sid_a),
                    created_at=t0 + timedelta(seconds=1),
                ),
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content="Câu hỏi không có căn cứ",
                    created_at=t0 + timedelta(seconds=2),
                ),
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json={
                        "status": "insufficient_evidence",
                        "claims": [{"text": "Mình không thể tổng hợp.", "basis": "general", "citations": []}],
                        "missing_parts": ["Thiếu căn cứ"],
                    },
                    created_at=t0 + timedelta(seconds=3),
                ),
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content="Từ đầu buổi đến giờ đã trao đổi gì?",
                    created_at=t0 + timedelta(seconds=4),
                ),
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json={
                        "status": "answered",
                        "claims": [{"text": "Đã trao đổi về hàm số.", "basis": "general", "label": RECAP_LABEL, "citations": []}],
                        "missing_parts": [],
                    },
                    created_at=t0 + timedelta(seconds=5),
                ),
            ]
        )

    with sqlite_db.SessionLocal() as session:
        turns, basis, _total, _last_id, _rolling = collect_compaction_snapshot(
            session, conv_id, frozenset({sid_a})
        )

    assert turns == [
        {"role": "user", "content": "Hàm số là gì?"},
        {"role": "assistant", "content": "Hàm số là quy tắc tương ứng duy nhất."},
    ]
    assert basis == [sid_a]


def test_build_condense_history_with_sources_tracks_sources_across_long_window(sqlite_db):
    from app.modules.tutor.service import build_condense_history_with_sources

    sid_a = str(uuid4())
    sid_b = str(uuid4())
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 6, 20, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            Conversation(
                id=conv_id,
                school_id=SCHOOL_ID,
                class_id=CLASS_ID,
                user_id=USER_ID,
                title="Cửa sổ lịch sử dài",
                default_mode=TutorMode.QUICK_QA,
            )
        )
        session.flush()
        for idx in range(6):
            sid = sid_a if idx < 2 else sid_b
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Câu hỏi lượt {idx + 1}",
                    created_at=t0 + timedelta(seconds=idx * 2),
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    rendered_payload_json=_rendered_source_reply(f"Trả lời lượt {idx + 1}", sid),
                    created_at=t0 + timedelta(seconds=idx * 2 + 1),
                )
            )

    with sqlite_db.SessionLocal() as session:
        turns, used_sources = build_condense_history_with_sources(
            session, conv_id, frozenset({sid_a, sid_b}), limit=16
        )

    assert len(turns) == 12
    assert turns[0]["content"] == "Câu hỏi lượt 1"
    assert used_sources == frozenset({sid_a, sid_b})


