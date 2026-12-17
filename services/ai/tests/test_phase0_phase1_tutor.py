"""Phase 0 & Phase 1 tests for AI Tutor telemetry, fallback safety, session routing, and deadline transparency."""

from __future__ import annotations

from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from rag.generation.contracts.errors import GenerationUnavailable
from rag.generation.pipeline import GenerationCancelled
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.deadline import DeadlineExceeded
from rag.generation.runtime.scheduler import SchedulerBusy
from rag.generation.tasks.qa.render import REFUSAL_NOTICE
from rag.generation.tasks.qa.step import StepSession

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.models import TutorMode
from app.modules.tutor.telemetry import TutorTelemetry
from app.runtime.rag_runtime import RagRuntime


def _grant():
    src = str(uuid4())
    return ActiveGrant(source_id=src, document_id=uuid4(), document_version_id=uuid4())


def _snapshot(*grants: ActiveGrant) -> GrantSnapshot:
    return GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=tuple(grants))


def _evidence(source_id: str, quote: str = "Phương trình đặc trưng là r^2 - 5r + 6 = 0."):
    return [
        {
            "id": "S1",
            "title": "Toán 12 > Chương 1",
            "text": quote,
            "record": {
                "source_id": source_id,
                "section_path": ["Toán 12", "Chương 1"],
                "text": quote,
                "source_spans": [
                    {"source_id": source_id, "start": 0, "end": len(quote), "source_start": 0, "source_end": len(quote)}
                ],
            },
        }
    ]


def _fake_runtime(*, telemetry: TutorTelemetry | None = None, has_reranker: bool = False):
    return SimpleNamespace(
        settings=Settings(
            ai_turn_deadline_seconds=10.0,
            ai_qa_judge_enabled=False,
            ai_sentence_id_citations=True,
            ai_step_v2_enabled=True,
            ai_soft_landing_enabled=True,
        ),
        tutor_telemetry=telemetry if telemetry is not None else TutorTelemetry(),
        pipeline=lambda: object(),
        reranker=lambda: None,
        try_reranker=lambda: None,
        has_reranker_config=lambda: has_reranker,
        get_query_vectors=lambda *_a, **_k: {},
        store_query_vectors=lambda *_a, **_k: None,
        canonical_records=lambda _vid, _sha=None: [],
        retrieval_pool=None,
    )


def test_tutor_telemetry_is_k5_safe_and_computes_percentiles():
    t = TutorTelemetry(window_size=100)
    t.record_turn(
        mode="quick_qa",
        path="dense_rerank",
        refusal_reason="sensitive raw student question MUST BE BUCKETED",
        rerank_status="applied",
        step_event="step_started",
        turn_ms=10.0,
        retrieval_ms=4.0,
        generation_ms=6.0,
        truncated_queries=1,
        judge_dropped=1,
        judge_deadline=True,
        fallback_used=True,
        condensed=True,
    )
    t.record_turn(
        mode="INVALID_TEXT",
        path="custom_path",
        refusal_reason="deadline_exceeded",
        turn_ms=30.0,
        generation_ms=25.0,
    )
    t.record_terminal("completed")
    snap = t.snapshot()
    assert snap["turns_recorded"] == 2
    assert snap["turns_by_status"] == {"completed": 1}
    assert "sensitive raw student question" not in str(snap)
    assert snap["refusal_reasons"] == {"other": 1, "deadline_exceeded": 1}
    assert snap["turns_by_mode"] == {"quick_qa": 1, "unknown": 1}
    assert snap["guard_counters"]["query_truncated_for_embedding"] == 1
    assert snap["guard_counters"]["judge_deadline_exceeded"] == 1
    assert snap["latency"]["turn"]["count"] == 2
    assert snap["latency"]["turn"]["p50_ms"] == 20.0
    assert snap["latency"]["turn"]["p95_ms"] >= 28.0

    t.reset()
    assert t.snapshot()["turns_recorded"] == 0


def test_try_reranker_returns_none_when_misconfigured_model_fails(monkeypatch):
    import app.runtime.rag_runtime as rag_runtime_mod

    monkeypatch.setattr(
        rag_runtime_mod,
        "HttpCrossEncoderReranker",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad reranker url")),
    )
    runtime = RagRuntime(
        Settings(
            ai_reranker_mode="http",
            ai_reranker_api_url="https://reranker.example.com/v1/reranking",
            ai_reranker_model="nvidia/nemotron-3.5-rerank-1b",
        )
    )
    assert runtime.has_reranker_config() is True
    with pytest.raises(AppError) as exc:
        runtime.reranker()
    assert exc.value.status_code == 503
    assert runtime.try_reranker() is None


def test_retrieval_context_hint_avoids_standalone_duplication_while_generation_keeps_it(monkeypatch):
    grant = _grant()
    ev = _evidence(grant.source_id)
    captured_retrieve_hints: list[str] = []
    captured_quick_hints: list[str] = []

    monkeypatch.setattr(
        generation,
        "condense",
        lambda *_a, **_k: {
            "standalone_question": "Phương trình đặc trưng có dạng gì?",
            "intent": "DOC_QUESTION",
            "needs_retrieval": True,
            "condensed": True,
            "provenance": [],
        },
    )

    def fake_retrieve_records(_db, _rt, _q, _sc, _c, *, context_hint="", **_kw):
        captured_retrieve_hints.append(context_hint)
        return []

    monkeypatch.setattr(generation, "_retrieve_records", fake_retrieve_records)
    monkeypatch.setattr(generation, "expand_query", lambda *_a, **_k: {"queries": ["mở rộng 1"], "provenance": []})

    def fake_retrieve_multi(_db, _rt, queries, _sc, _c, *, context_hint="", **_kw):
        captured_retrieve_hints.append(f"multi:{context_hint}")
        return ev

    monkeypatch.setattr(generation, "_retrieve_multi", fake_retrieve_multi)

    def fake_quick(_pipe, *, context_hint="", **_kw):
        captured_quick_hints.append(context_hint)
        return {
            "status": "answered",
            "claims": [{"text": "Là r^2 - 5r + 6 = 0.", "basis": "source", "evidence": [{"source_id": grant.source_id, "quote": ev[0]["text"], "source_spans": []}]}],
            "missing_parts": [],
            "provenance": [],
        }

    monkeypatch.setattr(generation, "answer_quick", fake_quick)

    tel = TutorTelemetry()
    rt = _fake_runtime(telemetry=tel)
    res = generation.generate_turn(
        "Còn dạng thì sao?",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        history=[{"role": "user", "content": "Phương trình đặc trưng là gì?"}],
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="ASK",
    )
    assert res.rendered["status"] == "answered"
    assert captured_retrieve_hints == ["", "multi:"]
    assert captured_quick_hints[0].startswith("Phương trình đặc trưng có dạng gì?")
    snap = tel.snapshot()
    assert snap["turns_recorded"] == 1
    assert snap["guard_counters"]["condense_called"] == 1


def test_retrieve_records_falls_back_per_doc_on_value_error_and_propagates_permission_error():
    g1 = _grant()
    g2 = _grant()
    snap = _snapshot(g1, g2)
    tel_metrics: dict = {}

    class _OverflowRetriever:
        def __init__(self) -> None:
            self.children = {"c1": {"source_id": g1.source_id}}
            self.identity = {"profile_id": "p1"}
            self.config = None

        def retrieve(self, *_a, **_kw):
            raise ValueError("query exceeds max tokens")

    fallback_rec = _evidence(
        g1.source_id, "Phương trình đặc trưng là r^2 + pr + q = 0 trong tài liệu fallback."
    )[0]["record"]
    canonical_map = {g1.document_version_id: [fallback_rec], g2.document_version_id: []}
    rt = _fake_runtime()

    recs = generation._retrieve_records(
        None,
        rt,
        "Phương trình đặc trưng",
        snap,
        Event(),
        canonical_records=canonical_map,
        corpora=lambda: [(g1, _OverflowRetriever())],
        _metrics=tel_metrics,
    )
    assert recs and recs[0]["source_id"] == g1.source_id
    assert tel_metrics["fallback_used"] is True
    assert tel_metrics["path"] == "bm25_fallback"

    class _RevokedRetriever:
        def __init__(self) -> None:
            self.children = {"c1": {"source_id": g1.source_id}}
            self.identity = {"profile_id": "p1"}
            self.config = None

        def retrieve(self, *_a, **_kw):
            raise PermissionError("access changed")

    with pytest.raises(PermissionError):
        generation._retrieve_records(
            None,
            rt,
            "Phương trình đặc trưng",
            snap,
            Event(),
            canonical_records=canonical_map,
            corpora=lambda: [(g1, _RevokedRetriever())],
        )


def test_off_task_escapes_step_session_while_question_preserves_it(monkeypatch):
    grant = _grant()
    ev = _evidence(grant.source_id)
    session = StepSession(
        plan={
            "version": "qa-step-plan-2",
            "status": "planned",
            "problem": "Giải y'' - 5y' + 6y = 0",
            "final_answer": "y = C_1 e^{2x} + C_2 e^{3x}",
            "steps": [{"goal": "Lập pt đặc trưng", "expected": "r^2 - 5r + 6 = 0", "evidence": [], "hints": ["Gợi ý 1"]}],
            "_ai_sources": [grant.source_id],
            "_ai_recent_turns": [],
        },
        config=TutorConfig().to_dict(),
    )
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: ev)
    monkeypatch.setattr(
        generation,
        "answer_quick",
        lambda *_a, **_k: {
            "status": "answered",
            "claims": [{"text": "Phản ứng xà phòng hóa tạo muối.", "basis": "source", "evidence": [{"source_id": grant.source_id, "quote": ev[0]["text"], "source_spans": []}]}],
            "missing_parts": [],
            "provenance": [],
        },
    )

    # 1) verdict == "question" preserves StepSession
    monkeypatch.setattr(
        generation,
        "check_step_v2",
        lambda *_a, **_k: {"kind": "side_question", "verdict": "question", "step": 1, "method": "model", "provenance": []},
    )
    tel = TutorTelemetry()
    rt = _fake_runtime(telemetry=tel)
    res_q = generation.generate_turn(
        "Tại sao lại lập phương trình đặc trưng?",
        TutorMode.QUICK_QA,
        session,
        _snapshot(grant),
        Event(),
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="CHECK",
    )
    assert res_q.step_session is session
    assert "step" in res_q.rendered

    # 2) verdict == "off_task" about new study topic releases old StepSession
    monkeypatch.setattr(
        generation,
        "check_step_v2",
        lambda *_a, **_k: {"kind": "side_question", "verdict": "off_task", "step": 1, "method": "model", "provenance": []},
    )
    res_off = generation.generate_turn(
        "Hôm nay đổi sang ôn bài phản ứng este nhé?",
        TutorMode.QUICK_QA,
        session,
        _snapshot(grant),
        Event(),
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="CHECK",
    )
    assert res_off.step_session is None
    assert "step" not in res_off.rendered
    assert tel.snapshot()["guard_counters"]["off_task_rerouted"] == 1
    assert tel.snapshot()["guard_counters"]["side_question_kept"] == 1


def test_step_advance_omits_previous_step_citations(monkeypatch):
    grant = _grant()
    cite_step1 = {"source_id": grant.source_id, "quote": "Trích dẫn bước 1.", "source_spans": []}
    cite_step2 = {"source_id": grant.source_id, "quote": "Trích dẫn bước 2.", "source_spans": []}
    session = StepSession(
        plan={
            "version": "qa-step-plan-2",
            "status": "planned",
            "problem": "Giải bài",
            "final_answer": "4",
            "steps": [
                {"goal": "Bước 1", "expected": "2", "evidence": [cite_step1], "hints": ["h1"]},
                {"goal": "Bước 2", "expected": "4", "evidence": [cite_step2], "hints": ["h2"]},
            ],
            "_ai_sources": [grant.source_id],
            "_ai_recent_turns": [],
        },
        config=TutorConfig().to_dict(),
    )
    monkeypatch.setattr(
        generation,
        "check_step_v2",
        lambda *_a, **_k: {
            "kind": "step_correct",
            "step": 1,
            "feedback": "Đúng bước 1.",
            "next_hint": {"kind": "hint", "step": 2, "level": 1, "goal": "Bước 2", "text": "Gợi ý bước 2", "citations": [cite_step2]},
            "provenance": [],
        },
    )
    res = generation.generate_turn(
        "2",
        TutorMode.STEP_BY_STEP,
        session,
        _snapshot(grant),
        Event(),
        runtime=_fake_runtime(),
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="CHECK",
    )
    quotes = [c["quote"] for c in res.rendered["claims"][0]["citations"]]
    assert quotes == ["Trích dẫn bước 2."]


@pytest.mark.parametrize(
    ("exc_cls", "expected_reason"),
    [
        (DeadlineExceeded, "deadline_exceeded"),
        (SchedulerBusy, "generator_busy"),
        (GenerationUnavailable, "generator_unavailable"),
    ],
)
def test_primary_availability_errors_return_transparent_notices_while_cancel_raises_409(
    monkeypatch, exc_cls, expected_reason
):
    grant = _grant()
    ev = _evidence(grant.source_id)
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: ev)
    monkeypatch.setattr(generation, "answer_quick", lambda *_a, **_k: (_ for _ in ()).throw(exc_cls()))

    res_quick = generation.generate_turn(
        "Phương trình đặc trưng là gì?",
        TutorMode.QUICK_QA,
        None,
        _snapshot(grant),
        Event(),
        runtime=_fake_runtime(),
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="ASK",
    )
    assert res_quick.rendered["status"] == "insufficient_evidence"
    assert res_quick.rendered["refusal_reason"] == expected_reason
    assert res_quick.rendered["notice"] == REFUSAL_NOTICE[expected_reason]

    monkeypatch.setattr(generation, "start_session_v2", lambda *_a, **_k: (_ for _ in ()).throw(exc_cls()))
    res_step = generation.generate_turn(
        "Giải giúp bài y'' - 5y' + 6y = 0",
        TutorMode.STEP_BY_STEP,
        None,
        _snapshot(grant),
        Event(),
        runtime=_fake_runtime(),
        database=None,
        config=TutorConfig(),
        grade=12,
        operation="ASK",
    )
    assert res_step.rendered["status"] == "insufficient_evidence"
    assert res_step.rendered["refusal_reason"] == expected_reason
    assert res_step.rendered["notice"] == REFUSAL_NOTICE[expected_reason]

    # Cancelled must ALWAYS raise AppError(409)
    monkeypatch.setattr(generation, "answer_quick", lambda *_a, **_k: (_ for _ in ()).throw(GenerationCancelled()))
    with pytest.raises(AppError) as cancel_exc:
        generation.generate_turn(
            "Phương trình đặc trưng là gì?",
            TutorMode.QUICK_QA,
            None,
            _snapshot(grant),
            Event(),
            runtime=_fake_runtime(),
            database=None,
            config=TutorConfig(),
            grade=12,
            operation="ASK",
        )
    assert cancel_exc.value.status_code == 409
