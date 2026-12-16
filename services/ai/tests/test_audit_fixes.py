"""Regression tests for the 2026-11-29 architecture audit fixes (AI service side).

ISS-01 turn deadline, ISS-02 re-authorization before the model, ISS-08 class-level
rerank, ISS-10 atom-safe evidence windows, ISS-13 one corpus lookup per turn,
ISS-14 index generation GC, ISS-19 unexpected producer errors end as FAILED.
"""

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from typing import ClassVar
from uuid import UUID, uuid4

import pytest
from rag.generation.runtime.deadline import current_deadline
from rag.search.text_reranking import PairBudgetError

from app.common.errors import AppError
from app.integrations.core_client import CurrentUser
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import collect_unreferenced_generations
from app.modules.tutor import generation
from app.modules.tutor.canonical_fallback import _atom_safe_bounds, fit_quotable_evidence
from app.modules.tutor.models import Conversation, Message, MessageStatus, TutorMode
from app.modules.tutor.streaming import make_reauthorizer, stream_turn
from app.runtime.executor import RagExecutor
from app.runtime.rag_runtime import CancelRegistry

CLASS_ID = UUID("00000000-0000-0000-0000-00000000c1a5")
SCHOOL_ID = UUID("00000000-0000-0000-0000-0000000005c0")


def _grant(source: str | None = None) -> ActiveGrant:
    version = uuid4()
    return ActiveGrant(
        document_id=uuid4(), document_version_id=version, source_id=source or str(version)
    )


def _snapshot(*grants: ActiveGrant) -> GrantSnapshot:
    return GrantSnapshot(class_id=CLASS_ID, school_id=SCHOOL_ID, grants=tuple(grants))


# --- ISS-01: deadline -------------------------------------------------------------


def test_wait_timeout_for_required_calls_is_never_unbounded():
    assert generation._budget_timeout(time.monotonic() + 1.0) is None  # optional step: skip
    assert generation._wait_timeout(time.monotonic() + 1.0) == pytest.approx(1.0, abs=0.05)
    assert generation._wait_timeout(time.monotonic() - 5) == 0.0
    assert generation._wait_timeout(time.monotonic() + 60) == 10.0


def test_generate_turn_binds_one_absolute_deadline(monkeypatch):
    seen = {}

    def fake_impl(*_args, **kwargs):
        seen["scope"] = current_deadline()
        seen["kwarg"] = kwargs["deadline"]
        return "ok"

    monkeypatch.setattr(generation, "_generate_turn", fake_impl)
    runtime = SimpleNamespace(settings=SimpleNamespace(ai_turn_deadline_seconds=7.0))
    before = time.monotonic()
    assert generation.generate_turn("q", TutorMode.QUICK_QA, None, _snapshot(), Event(),
                                    runtime=runtime) == "ok"
    assert seen["scope"] == seen["kwarg"]
    assert before + 6.9 <= seen["scope"] <= time.monotonic() + 7.0
    assert current_deadline() is None  # scope does not leak past the turn


# --- ISS-02: fresh authorization right before evidence reaches the model ----------


def test_reauthorizer_rejects_revoked_grant_and_fails_closed_on_timeout():
    kept, revoked = _grant(), _grant()
    initial = _snapshot(kept, revoked)

    async def scenario():
        loop = asyncio.get_running_loop()

        async def shrunk():
            return _snapshot(kept)

        async def same():
            return _snapshot(kept, revoked)

        async def hangs():
            await asyncio.sleep(5)

        revoke = make_reauthorizer(loop, shrunk, initial, timeout=1)
        keep = make_reauthorizer(loop, same, initial, timeout=1)
        slow = make_reauthorizer(loop, hangs, initial, timeout=0.2)
        results = []
        for check in (revoke, keep, slow):
            try:
                results.append(await asyncio.to_thread(check))
            except AppError as exc:
                results.append(exc.status_code)
        return results

    revoked_status, current, timeout_status = asyncio.run(scenario())
    assert revoked_status == 403
    assert isinstance(current, GrantSnapshot)
    assert timeout_status == 503


def _turn_runtime(**settings):
    defaults = {
        "ai_sentence_id_citations": True,
        "ai_step_v2_enabled": True,
        "ai_soft_landing_enabled": False,
        "ai_turn_deadline_seconds": 25.0,
        "ai_qa_judge_enabled": False,
    }
    defaults.update(settings)
    return SimpleNamespace(
        settings=SimpleNamespace(**defaults),
        pipeline=lambda: object(),
        canonical_records=lambda _vid, _sha=None: [],
    )


def _evidence(source_id: str) -> list[dict]:
    return [{"id": "e1", "title": "t", "text": "Định lý Pythagore.",
             "record": {"source_id": source_id, "page": 1, "section_path": ["d"], "text": "x",
                        "source_spans": []}}]


def test_revoked_grant_never_reaches_the_answer_model(monkeypatch):
    grant = _grant()
    called = []
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: _evidence(grant.source_id))
    monkeypatch.setattr(generation, "answer_quick", lambda *a, **k: called.append(1))

    def revoked():
        raise AppError(403)

    with pytest.raises(AppError) as exc:
        generation.generate_turn(
            "Định lý Pythagore phát biểu thế nào?", TutorMode.QUICK_QA, None, _snapshot(grant),
            Event(), runtime=_turn_runtime(), database=None, config=generation.TutorConfig(),
            grade=8, operation="ASK", reauthorize=revoked,
        )
    assert exc.value.status_code == 403
    assert called == []


def test_reauthorize_runs_before_each_evidence_call(monkeypatch):
    grant = _grant()
    order = []
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: _evidence(grant.source_id))

    def fake_answer(*_a, **_k):
        order.append("model")
        return {"status": "answered", "claims": [], "missing_parts": [], "provenance": []}

    monkeypatch.setattr(generation, "answer_quick", fake_answer)
    generation.generate_turn(
        "Định lý Pythagore phát biểu thế nào?", TutorMode.QUICK_QA, None, _snapshot(grant),
        Event(), runtime=_turn_runtime(), database=None, config=generation.TutorConfig(),
        grade=8, operation="ASK", reauthorize=lambda: order.append("auth"),
    )
    assert order[:2] == ["auth", "model"]


# --- ISS-08: class-level rerank -------------------------------------------------


class _BudgetReranker:
    """Raises like OnnxCrossEncoder when any text is longer than ``limit`` chars."""

    def __init__(self, limit: int):
        self.limit = limit
        self.calls = []

    def score(self, _question, texts):
        self.calls.append(list(texts))
        if any(len(text) > self.limit for text in texts):
            raise PairBudgetError("cross-encoder pair overflow; truncation is forbidden")
        return [float(text.count("đúng")) for text in texts], {}


def test_rerank_scores_children_and_one_long_candidate_does_not_cancel_rerank():
    retriever = SimpleNamespace(children={
        "c1": {"search_text": "sai"},
        "c2": {"search_text": "đúng đúng"},
    })
    candidates = [
        {"source_id": "s1", "child_ids": ["c1"], "text": "packed one"},
        {"source_id": "canon", "text": "x" * 500},  # over budget, no children
        {"source_id": "s1", "child_ids": ["c1", "c2"], "text": "packed " + "y" * 900},
        {"source_id": "canon", "text": "đúng"},
    ]
    ordered, _ = generation._rerank_candidates_with_status(
        _BudgetReranker(100), "q", candidates, {"s1": retriever}
    )
    # Scored candidates are ordered by score first; unscorable ones follow in RRF order.
    assert ordered[0] is candidates[2]  # max over children: "đúng đúng" = 2
    assert ordered[1] is candidates[3]  # "đúng" = 1
    assert ordered[2] is candidates[0]  # "sai" = 0
    assert ordered[3] is candidates[1]  # unscorable trails instead of pinning a top slot


def test_rerank_runtime_failure_keeps_rrf_order():
    class Broken:
        def score(self, *_args):
            raise RuntimeError("onnx failed")

    ordered, _ = generation._rerank_candidates_with_status(Broken(), "q", [{"text": "a"}, {"text": "b"}], {})
    assert ordered is None


# --- ISS-10: atom-safe evidence windows -----------------------------------------


def test_atom_safe_bounds_never_cut_inside_display_math_or_environment():
    text = (
        "Mở đầu bài học về phương trình bậc hai và công thức nghiệm. "
        "$$\nx = \\frac{-b \\pm \\sqrt{\\Delta}}{2a}\n$$ "
        "Sau đó ta xét \\begin{cases} x + y = 3 \\\\ x - y = 1 \\end{cases} rồi kết luận về nghiệm."
    )
    inside_math = text.index("\\frac")
    start, end = _atom_safe_bounds(text, 0, inside_math)
    assert "$$" not in text[start:end]
    start, end = _atom_safe_bounds(text, inside_math, len(text))
    assert text[start:end].count("$$") % 2 == 0
    assert "\\end{cases}" in text[start:end] or "\\begin{cases}" not in text[start:end]
    inside_env = text.index("x - y")
    start, end = _atom_safe_bounds(text, 0, inside_env)
    assert "\\begin{cases}" not in text[start:end]


def test_fit_quotable_evidence_windows_keep_math_balanced():
    body = " ".join(f"Câu mô tả số {i} về hàm số bậc hai và đồ thị parabol." for i in range(40))
    text = body[:700] + " $$\ny = ax^2 + bx + c \\quad (a \\neq 0)\n$$ " + body[700:]
    record = {
        "source_id": "s1", "page": 1, "section_path": ["Toán 10"], "text": text,
        "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
    }
    for item in fit_quotable_evidence([record], question="parabol đồ thị hàm số bậc hai"):
        assert item["text"].count("$$") % 2 == 0


# --- ISS-13: one corpus lookup per turn -----------------------------------------


def test_turn_corpora_computed_once_across_retrieval_and_rescue(monkeypatch):
    lookups = []
    monkeypatch.setattr(generation, "active_corpora", lambda *a: lookups.append(1) or iter(()))
    monkeypatch.setattr(generation, "fit_quotable_evidence", lambda records, question="": records)
    monkeypatch.setattr(generation, "expand_query", lambda *a, **k: {
        "queries": ["a", "b", "c"], "provenance": []})
    runtime = _turn_runtime()
    runtime.canonical_records = lambda _vid, _sha=None: []
    runtime.store_query_vectors = lambda _entries: None
    generation.generate_turn(
        "Định lý Pythagore phát biểu thế nào?", TutorMode.QUICK_QA, None, _snapshot(_grant()),
        Event(), runtime=runtime, database=None, config=generation.TutorConfig(), grade=8,
        operation="ASK", canonical_records={},
    )
    assert len(lookups) == 1


# --- ISS-14: index generation GC ------------------------------------------------


def _age(path, seconds):
    old = time.time() - seconds
    for item in [path, *path.rglob("*")]:
        os.utime(item, (old, old))


def test_gc_keeps_referenced_fresh_and_recently_unreferenced_generations(sqlite_db, tmp_path):
    root = tmp_path / "index"
    root.mkdir()
    referenced, stale, fresh = uuid4(), uuid4(), uuid4()
    for gen in (referenced, stale, fresh):
        (root / str(gen)).mkdir()
        (root / str(gen) / "manifest.json").write_text("{}", encoding="utf-8")
    (root / "not-a-generation").mkdir()
    _age(root / str(referenced), 10 * 86400)
    _age(root / str(stale), 10 * 86400)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(IndexedDocumentVersion(
            document_version_id=uuid4(), document_id=uuid4(), source_sha256="a" * 64,
            status=IndexStatus.READY, corpus_generation_id=referenced,
            artifact_path=str(root / str(referenced)),
        ))
    seen: dict = {}
    now = time.time()
    # First pass only records the unreferenced generation.
    assert collect_unreferenced_generations(sqlite_db, root, seen, grace_seconds=3600, now=now) == 0
    assert stale in seen and fresh in seen
    # An in-flight build keeps writing into ``fresh``.
    later = now + 7000
    for item in [root / str(fresh), *(root / str(fresh)).rglob("*")]:
        os.utime(item, (later, later))
    # A later pass after the grace removes only the idle, unreferenced one.
    assert collect_unreferenced_generations(
        sqlite_db, root, seen, grace_seconds=3600, now=now + 7200
    ) == 1
    assert not (root / str(stale)).exists()
    assert (root / str(referenced)).exists()
    assert (root / "not-a-generation").exists()
    assert (root / str(fresh)).exists()


# --- ISS-19: unexpected producer errors end the turn as FAILED ------------------


class _Core:
    async def check_access(self, class_id, user, action, correlation_id):
        return SimpleNamespace(allowed=True, class_status="ACTIVE")


class _Learning:
    async def require_tutor_available(self, *_args):
        return None


class _Document:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)

    async def active_grants(self, *_args):
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]


def _conversation(sqlite_db, user):
    conversation_id = uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(Conversation(
            id=conversation_id, user_id=user.id, class_id=CLASS_ID, school_id=SCHOOL_ID,
            title="t", default_mode=TutorMode.QUICK_QA, updated_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        ))
    return conversation_id


async def _drain(events):
    return [chunk async for chunk in events]


def _stream(sqlite_db, document, generate):
    user = CurrentUser(id=uuid4(), school_id=SCHOOL_ID, roles=("STUDENT",), status="ACTIVE")
    conversation_id = _conversation(sqlite_db, user)
    runtime = SimpleNamespace(
        cancellations=CancelRegistry(),
        executor=RagExecutor(2, 3),
        settings=SimpleNamespace(ai_stale_operation_seconds=300, ai_dependency_timeout_seconds=3),
        canonical_records=lambda _vid, _sha=None: [],
    )
    chunks = asyncio.run(_drain(stream_turn(
        sqlite_db, runtime, _Core(), document, _Learning(), user, conversation_id,
        "Câu hỏi?", TutorMode.QUICK_QA, "corr", generate,
    )))
    with sqlite_db.SessionLocal() as session:
        status = session.query(Message.status).filter(
            Message.conversation_id == conversation_id, Message.role == "ASSISTANT"
        ).scalar()
    return chunks, status


def test_unexpected_engine_error_marks_turn_failed_with_terminal_event(sqlite_db):
    def generate(*_args, **_kwargs):
        raise PermissionError("authorization changed during retrieval; discard and retry")

    chunks, status = _stream(sqlite_db, _Document([_snapshot()]), generate)
    assert status == MessageStatus.FAILED
    last = chunks[-1].decode()
    assert last.startswith("event: message")
    assert json.loads(last.split("data: ", 1)[1])["status"] == "FAILED"


def test_revocation_inside_the_turn_fails_before_the_model(sqlite_db):
    grant = _grant()
    document = _Document([_snapshot(grant), _snapshot()])  # second check: grant revoked
    reached_model = []

    def generate(*_args, reauthorize=None, **_kwargs):
        reauthorize()  # what generate_turn does right before an evidence-bearing call
        reached_model.append(True)

    _chunks, status = _stream(sqlite_db, document, generate)
    assert status == MessageStatus.FAILED
    assert reached_model == []


# --- Workstream 1 audit regression tests -----------------------------------------


def test_guidance_only_and_step_fallback_never_trigger_soft_landing_or_rescue(monkeypatch):
    from rag.generation.policy.config import TutorConfig

    grant = _grant()
    ev = [
        {
            "id": "S1",
            "title": "Toán 10",
            "text": "Ví dụ giải x^2 - 5x + 6 = 0 thu được x = 2 và x = 3.",
            "record": {
                "source_id": grant.source_id,
                "page": 10,
                "section_path": ["Toán 10"],
                "text": "Ví dụ giải x^2 - 5x + 6 = 0 thu được x = 2 và x = 3.",
                "_retrieval_arms": ["dense", "lexical"],
                "source_spans": [{"start": 0, "end": 53, "source_start": 0, "source_end": 53, "page": 10}],
            },
        }
    ]
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: ev)
    expand_calls = []
    soft_calls = []
    monkeypatch.setattr(generation, "expand_query", lambda *a, **k: expand_calls.append(1) or {"queries": [], "provenance": []})
    monkeypatch.setattr(
        generation,
        "_build_soft_landing_pointer",
        lambda *a, **k: soft_calls.append(1) or {"status": "insufficient_evidence", "claims": [{"text": "leak", "basis": "source", "evidence": []}], "missing_parts": []},
    )
    seen_guidance = []
    monkeypatch.setattr(
        generation,
        "answer_quick",
        lambda *a, **k: seen_guidance.append(k.get("guidance_only")) or {
            "status": "insufficient_evidence",
            "claims": [],
            "missing_parts": [],
            "flags": ["claim_dropped_guidance_only", "all_source_claims_dropped"],
            "provenance": [],
        },
    )

    runtime = _turn_runtime(ai_soft_landing_enabled=True)
    # 1) QUICK_QA with concrete exercise example and allow_solution_reveal=False -> stays QUICK_QA + guidance_only=True
    res = generation.generate_turn(
        "Ví dụ 1: giải phương trình x^2 - 5x + 6 = 0",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(allow_solution_reveal=False),
        grade=10,
        operation="ASK",
    )
    assert seen_guidance == [True]
    assert res.rendered["status"] == "insufficient_evidence"
    assert res.rendered["claims"] == []
    assert expand_calls == []
    assert soft_calls == []

    # 2) STEP_BY_STEP fallback when start_fn fails with schema_violation -> never triggers soft landing
    monkeypatch.setattr(
        generation,
        "start_session_v2",
        lambda *a, **k: {"status": "insufficient_evidence", "session": None, "error_code": "schema_violation", "provenance": []},
    )
    step_res = generation.generate_turn(
        "Giải giúp em phương trình x^2 - 5x + 6 = 0",
        TutorMode.STEP_BY_STEP,
        None,
        _snapshot(grant),
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(allow_solution_reveal=False),
        grade=10,
        operation="ASK",
    )
    assert step_res.rendered["status"] == "insufficient_evidence"
    assert step_res.rendered["claims"] == []
    assert soft_calls == []


@pytest.mark.parametrize("error_cls", ["DeadlineExceeded", "SchedulerBusy"])
def test_optional_generation_steps_fail_soft_while_cancel_and_403_propagate(monkeypatch, error_cls):
    from rag.generation.pipeline import GenerationCancelled
    from rag.generation.policy.config import TutorConfig
    from rag.generation.runtime.deadline import DeadlineExceeded
    from rag.generation.runtime.scheduler import SchedulerBusy

    exc_cls = DeadlineExceeded if error_cls == "DeadlineExceeded" else SchedulerBusy
    grant = _grant()
    ev = _evidence(grant.source_id)
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: ev)
    monkeypatch.setattr(generation, "_retrieve_multi", lambda *a, **k: [{**ev[0], "text": "Extra.", "record": {**ev[0]["record"], "page": 2}}])

    # 1) Optional condense + optional quick retry fail soft
    monkeypatch.setattr(generation, "condense", lambda *a, **k: (_ for _ in ()).throw(exc_cls()))
    call_count = {"quick": 0}

    def quick_incomplete(*_a, **_k):
        call_count["quick"] += 1
        if call_count["quick"] == 1:
            return {"status": "insufficient_evidence", "refusal_reason": "generation_not_complete", "claims": [], "missing_parts": [], "provenance": []}
        raise exc_cls()

    monkeypatch.setattr(generation, "answer_quick", quick_incomplete)
    res_retry = generation.generate_turn(
        "Nó có tính chất gì?",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        history=[{"role": "user", "content": "Hàm bậc hai"}],
        runtime=_turn_runtime(),
        database=None,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
    )
    assert res_retry.rendered["status"] == "insufficient_evidence"
    assert res_retry.rendered["refusal_reason"] == "generation_not_complete"

    # 2) Optional expand_query + optional quick rescue keep prior partially_answered result
    monkeypatch.setattr(
        generation,
        "answer_quick",
        lambda *_a, **_k: {
            "status": "partially_answered",
            "claims": [{"text": "Ý 1.", "basis": "general", "evidence": []}],
            "missing_parts": ["Ý 2"],
            "provenance": [],
        },
    )
    monkeypatch.setattr(generation, "expand_query", lambda *a, **k: (_ for _ in ()).throw(exc_cls()))
    res_partial = generation.generate_turn(
        "Quang hợp là gì và diễn ra ở đâu?",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        runtime=_turn_runtime(),
        database=None,
        config=TutorConfig(allow_general_knowledge=True),
        grade=8,
        operation="ASK",
    )
    assert res_partial.rendered["status"] == "partially_answered"
    assert res_partial.rendered["claims"][0]["text"] == "Ý 1."

    # Rescue answer_quick raising exc_cls also keeps prior partially_answered result
    monkeypatch.setattr(generation, "expand_query", lambda *a, **k: {"queries": ["q2"], "provenance": []})
    quick_n = {"n": 0}

    def quick_rescue_fail(*_a, **_k):
        quick_n["n"] += 1
        if quick_n["n"] == 1:
            return {
                "status": "partially_answered",
                "claims": [{"text": "Ý giữ lại.", "basis": "general", "evidence": []}],
                "missing_parts": ["Ý thiếu"],
                "provenance": [],
            }
        raise exc_cls()

    monkeypatch.setattr(generation, "answer_quick", quick_rescue_fail)
    res_rescue_soft = generation.generate_turn(
        "Quang hợp là gì?",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        runtime=_turn_runtime(),
        database=None,
        config=TutorConfig(allow_general_knowledge=True),
        grade=8,
        operation="ASK",
    )
    assert res_rescue_soft.rendered["claims"][0]["text"] == "Ý giữ lại."

    # 3) Optional step rescue and step fallback fail soft cleanly
    step_calls = {"n": 0}

    def step_rescue_fail(*_a, **_kw):
        step_calls["n"] += 1
        if step_calls["n"] == 1:
            return {"status": "insufficient_evidence", "session": None, "error_code": "schema_violation", "provenance": []}
        raise exc_cls()

    monkeypatch.setattr(generation, "start_session_v2", step_rescue_fail)
    monkeypatch.setattr(generation, "answer_quick", lambda *_a, **_k: (_ for _ in ()).throw(exc_cls()))
    res_step_soft = generation.generate_turn(
        "Giải giúp mình x + 1 = 2",
        TutorMode.STEP_BY_STEP,
        None,
        _snapshot(grant),
        Event(),
        runtime=_turn_runtime(),
        database=None,
        config=TutorConfig(),
        grade=8,
        operation="ASK",
    )
    assert res_step_soft.rendered["status"] == "insufficient_evidence"

    # 4) GenerationCancelled -> 409 and reauthorize -> 403 MUST still propagate
    monkeypatch.setattr(generation, "condense", lambda *a, **k: (_ for _ in ()).throw(GenerationCancelled()))
    with pytest.raises(AppError) as cancel_exc:
        generation.generate_turn(
            "Nó là gì?",
            TutorMode.QUICK_QA,
            None,
            _snapshot(grant),
            Event(),
            history=[{"role": "user", "content": "Bài 1"}],
            runtime=_turn_runtime(),
            database=None,
            config=TutorConfig(),
            grade=8,
            operation="ASK",
        )
    assert cancel_exc.value.status_code == 409

    monkeypatch.setattr(generation, "answer_quick", lambda *_a, **_k: {
        "status": "insufficient_evidence", "refusal_reason": "generation_not_complete",
        "claims": [], "missing_parts": [], "provenance": [],
    })
    auth_calls = {"n": 0}

    def revoke_on_retry():
        auth_calls["n"] += 1
        if auth_calls["n"] >= 2:
            raise AppError(403)
        return _snapshot(grant)

    with pytest.raises(AppError) as auth_exc:
        generation.generate_turn(
            "Quang hợp là gì?",
            TutorMode.QUICK_QA,
            None,
            _snapshot(grant),
            Event(),
            runtime=_turn_runtime(),
            database=None,
            config=TutorConfig(),
            grade=8,
            operation="ASK",
            reauthorize=revoke_on_retry,
        )
    assert auth_exc.value.status_code == 403


def test_make_reauthorizer_respects_deadline_scope():
    from rag.generation.runtime.deadline import deadline_scope

    grant = _grant()
    initial = _snapshot(grant)

    async def scenario():
        loop = asyncio.get_running_loop()

        async def slow():
            await asyncio.sleep(2.0)
            return initial

        check = make_reauthorizer(loop, slow, initial, timeout=5.0)

        def run_expired():
            with deadline_scope(time.monotonic() - 0.1):
                return check()

        def run_tight():
            with deadline_scope(time.monotonic() + 0.15):
                return check()

        with pytest.raises(AppError) as expired_exc:
            await asyncio.to_thread(run_expired)
        assert expired_exc.value.status_code == 503

        started = time.monotonic()
        with pytest.raises(AppError) as tight_exc:
            await asyncio.to_thread(run_tight)
        assert tight_exc.value.status_code == 503
        assert time.monotonic() - started < 1.0

    asyncio.run(scenario())


def test_learning_internal_endpoints_bind_deadline_scope(monkeypatch):
    from rag.generation.pipeline import TaskResult

    from app.modules.tutor import learning_internal

    seen_deadlines = []

    class FakePipeline:
        def run(self, spec, _task_input, _ev, **_kwargs):
            seen_deadlines.append((spec.name, current_deadline()))
            if spec.name == "assignment.grade_hint":
                return TaskResult(spec.name, spec.version, ok=True, value={"feedback": "Kiểm tra bước giải.", "limitations": "Chỉ đọc ghi chú."})
            return TaskResult(spec.name, spec.version, ok=True, value={"version": "v", "explanation": "Giải thích.", "evidence": []})

    runtime = SimpleNamespace(
        settings=SimpleNamespace(ai_turn_deadline_seconds=12.0),
        pipeline=lambda: FakePipeline(),
        canonical_records=lambda _vid, _sha=None: [{"page": 1, "text": "Hình vuông có bốn cạnh bằng nhau.", "source_spans": [{"start": 0, "end": 34, "source_start": 0, "source_end": 34}]}],
    )
    grant = _grant()
    scope = _snapshot(grant)
    api = SimpleNamespace(require_db=lambda: object(), runtime=runtime)
    monkeypatch.setattr(learning_internal, "active_source_texts", lambda *_a: iter(()))
    body_explain = learning_internal.ExplainMistakeRequest(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grade_level=8,
        question="Q",
        student_choice="A",
        correct_answer="B",
        misconception="M",
        approved_explanation="E",
        pinned_evidence=[{"source_id": grant.source_id, "source_spans": [{"start": 0, "end": 10}]}],
    )
    pins = [learning_internal.PinnedSource.model_validate(p) for p in body_explain.pinned_evidence]
    learning_internal._generate(body_explain, api, scope, pins)
    body_hint = learning_internal.GradeHintRequest(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        assignment_title="BT",
        instructions="Làm đầy đủ",
        submission_note="Em đã nộp",
    )
    learning_internal._run_grade_hint(body_hint, runtime, None)
    assert len(seen_deadlines) == 2
    assert all(dl is not None for _, dl in seen_deadlines)
    assert current_deadline() is None


def test_indexed_load_quiz_units_caps_tokens_and_ensures_quotable(monkeypatch):
    from rag.citations.source_quotes import source_quote_enums
    from rag.generation.tasks.quiz.blueprint import parse_quiz_spec

    from app.modules.quiz import service as quiz_service

    grant = _grant("s-idx")
    scope = _snapshot(grant)
    long_sentences = " ".join(f"Câu kiến thức thứ {i} về phương trình vi phân cấp hai." for i in range(120))
    fake_retriever = SimpleNamespace(
        children={
            "c1": {
                "id": "c1",
                "source_id": grant.source_id,
                "section_path": ["Chương 1"],
                "text": long_sentences,
                "retrieval_eligible": True,
                "source_spans": [{"start": 0, "end": len(long_sentences), "source_start": 0, "source_end": len(long_sentences)}],
            }
        }
    )
    monkeypatch.setattr(quiz_service, "active_corpora", lambda *_a: iter([(grant, fake_retriever)]))
    spec = parse_quiz_spec({
        "class_id": str(CLASS_ID),
        "purpose": "PRACTICE",
        "grade": 10,
        "subject": "Toán",
        "scope": [{"document_version_id": str(grant.document_version_id)}],
        "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1}],
    })
    runtime = SimpleNamespace(pipeline=lambda: SimpleNamespace(generator=None))
    units = quiz_service.load_quiz_units(None, runtime, scope, spec)
    assert len(units) >= 2
    assert all(u.token_count <= 450 for u in units)
    assert all(source_quote_enums([u.evidence()]).get("S1") for u in units)


def test_active_source_texts_skips_incompatible_corpus(sqlite_db, tmp_path):
    import numpy as np
    from rag.indexing.rag_corpus import TextDocument, build_corpus

    from app.modules.indexing.corpora import active_source_texts

    class StubEncoder:
        identity: ClassVar[dict] = {"adapter": "stub", "dimension": 4, "passage_prefix": ""}
        counter = SimpleNamespace(identity={"kind": "w", "unit": "tokens"}, count=lambda t: max(1, len(t.split())))

        def encode(self, texts, **_k):
            v = np.full((len(texts), 4), 0.5, dtype=np.float32)
            return v, {}

    grant = _grant()
    gen_id = uuid4()
    gen_dir = tmp_path.resolve() / str(gen_id)
    build_corpus([TextDocument(grant.source_id, "Nội dung cũ.")], gen_dir, encoder=StubEncoder(), source_projection="stale-projection-v0")
    with sqlite_db.SessionLocal.begin() as session:
        session.add(IndexedDocumentVersion(
            document_version_id=grant.document_version_id,
            document_id=grant.document_id,
            source_sha256="a" * 64,
            status=IndexStatus.READY,
            corpus_generation_id=gen_id,
            artifact_path=str(gen_dir),
        ))
    runtime = SimpleNamespace(
        settings=SimpleNamespace(ai_index_root=tmp_path),
        evict_retriever=lambda *_a: None,
        mark_index_needs_rebuild=lambda *_a, **_k: None,
    )
    assert list(active_source_texts(sqlite_db, runtime, _snapshot(grant))) == []
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, grant.document_version_id)
        assert row.status == IndexStatus.FAILED and row.error_code == "INDEX_NEEDS_REBUILD"


def test_record_failed_build_allows_retriable_backoff_with_document_id(sqlite_db):
    from datetime import timedelta

    from app.modules.indexing.service import claim_rebuild, record_failed_build

    doc_id, ver_id = uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        record_failed_build(session, ver_id, "b" * 64, document_id=doc_id, retry_after_seconds=60)
    assert claim_rebuild(sqlite_db, 60) is None
    with sqlite_db.SessionLocal.begin() as session:
        row = session.get(IndexedDocumentVersion, ver_id)
        assert row.document_id == doc_id and row.error_code == "INDEX_BUILD_FAILED"
        row.retry_after = datetime.now(UTC) - timedelta(seconds=1)
    claimed = claim_rebuild(sqlite_db, 60)
    assert claimed is not None and claimed[:2] == (doc_id, ver_id)


def test_worker_index_gc_persists_seen_across_restarts(sqlite_db, tmp_path):
    from app.background_worker import run_index_gc

    root = tmp_path / "index"
    root.mkdir()
    stale = uuid4()
    (root / str(stale)).mkdir()
    (root / str(stale) / "manifest.json").write_text("{}", encoding="utf-8")
    _age(root / str(stale), 10 * 86400)

    def make_runtime():
        return SimpleNamespace(
            settings=SimpleNamespace(ai_index_root=root, ai_index_gc_interval_seconds=0.0, ai_index_gc_grace_seconds=3600.0),
            index_gc_seen={},
            index_gc_last_run=None,
        )

    now = time.time()
    assert asyncio.run(run_index_gc(sqlite_db, make_runtime(), now=now)) == 0
    assert (root / ".gc_seen.json").is_file()
    assert (root / str(stale)).exists()

    # Fresh runtime simulates worker restart; second pass removes stale generation using persisted .gc_seen.json.
    assert asyncio.run(run_index_gc(sqlite_db, make_runtime(), now=now + 7200)) == 1
    assert not (root / str(stale)).exists()


def test_inline_math_atom_safe_and_stream_turn_reuses_prefetched_corpora(sqlite_db, monkeypatch):
    from app.modules.indexing import corpora
    from app.modules.tutor.streaming import TurnResult

    text = "Mở đầu về công thức nghiệm bậc hai. Giá trị \\$5 và $x = \\frac{-b}{2a}$ cùng $\\text{a}\\\\$ dùng để giải."
    inside = text.index("\\frac")
    start, end = _atom_safe_bounds(text, 0, inside)
    assert "\\frac" not in text[start:end] and text[start:end].endswith("và")
    in_escaped = text.index("\\text{a}")
    start2, end2 = _atom_safe_bounds(text, 0, in_escaped + 5)
    assert "\\text{a}" not in text[start2:end2] and text[start2:end2].endswith("cùng")

    grant = _grant()
    doc_calls = []

    class FakeDoc:
        async def active_grants(self, *_a):
            return _snapshot(grant)

        async def canonical_artifact(self, *_a):
            return None

    corpus_lookups = []
    fake_retriever = SimpleNamespace(children={})
    monkeypatch.setattr(corpora, "active_corpora", lambda *_a: corpus_lookups.append(1) or iter([(grant, fake_retriever)]))
    monkeypatch.setattr(generation, "active_corpora", lambda *_a: corpus_lookups.append(2) or iter([(grant, fake_retriever)]))

    seen_corpora_list = []

    def fake_generate(q, m, s, sc, c, *, canonical_records=None, reauthorize=None, corpora_list=None):
        seen_corpora_list.append(corpora_list)
        doc_calls.append(canonical_records)
        return TurnResult(rendered={"status": "answered", "claims": [], "missing_parts": []})

    _chunks, status = _stream(sqlite_db, FakeDoc(), fake_generate)
    assert status == MessageStatus.COMPLETED
    assert len(corpus_lookups) == 1
    assert seen_corpora_list == [[(grant, fake_retriever)]]


def test_grade_hint_allows_geometric_point_counts_but_rejects_scores():
    from rag.generation.contracts.errors import ContractError

    from app.modules.tutor.learning_internal import _grade_hint_validate

    ok = _grade_hint_validate(
        {
            "feedback": "Kiểm tra xem học sinh có xác định đủ 2 điểm cực trị và 3 điểm phân biệt không.",
            "limitations": "Chỉ đọc ghi chú nộp bài.",
        },
        {},
        [],
    )
    assert "2 điểm cực trị" in ok["feedback"]

    with pytest.raises(ContractError, match="grade_hint_contains_score"):
        _grade_hint_validate(
            {"feedback": "Bài làm xứng đáng 8 điểm.", "limitations": "Chỉ đọc ghi chú."},
            {},
            [],
        )
