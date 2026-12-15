"""P0 AI Tutor tests: C4 QUICK_QA guidance-only, 3-axis router, SOCIAL, RECAP fail-closed, grade pronouns."""
from __future__ import annotations

from threading import Event
from types import SimpleNamespace
from uuid import uuid4

from rag.generation.pipeline import TaskResult
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.render import RECAP_LABEL

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.models import TutorMode
from app.modules.tutor.routing import (
    _detect_pedagogical_directive,
    _is_social_ack,
    _needs_turn1_router,
)
from app.runtime.rag_runtime import RagRuntime


def _grant(source_id: str = "doc1") -> ActiveGrant:
    return ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id=source_id)


def _snapshot(*grants: ActiveGrant) -> GrantSnapshot:
    return GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=tuple(grants))


def _record(text: str, grant: ActiveGrant) -> dict:
    return {
        "id": f"rec-{uuid4().hex[:6]}",
        "source_id": grant.source_id,
        "document_id": str(grant.document_id),
        "document_version_id": str(grant.document_version_id),
        "document_name": "Phương trình vi phân",
        "section_path": ["Chương 1", "Mục 1.1"],
        "text": text,
        "page": 9,
        "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": 9}],
    }


def test_tier0_social_ack_and_directive_classifiers():
    assert _is_social_ack("Cảm ơn Lumi nhé!") is True
    assert _is_social_ack("em hiểu rồi") is True
    assert _is_social_ack("Em hiểu rồi, cảm ơn!") is True
    assert _is_social_ack("ok") is True
    assert _is_social_ack("Cảm ơn, thế còn định luật Newton?") is False
    assert _is_social_ack("hiểu rồi nhưng cho ví dụ khác") is False
    assert _needs_turn1_router("Tính A") is False
    assert _needs_turn1_router("Lumi ơi giúp mình") is True

    assert _detect_pedagogical_directive("Khó hiểu quá, giải thích đơn giản hơn đi") == "simplify"
    assert _detect_pedagogical_directive("Cho mình thêm một ví dụ minh họa") == "example_from_doc"
    assert _detect_pedagogical_directive("Trong Ví dụ 1, công thức là gì?") == "default"
    assert _detect_pedagogical_directive("Hỏi thử em một câu tự kiểm tra đi") == "check_question"
    assert _detect_pedagogical_directive("Giải bài y'' + 4y' + 3y = 0") == "default"


def test_social_and_meta_pronouns_by_grade(tmp_path, monkeypatch):
    grant = _grant("doc1")
    scope = _snapshot(grant)
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    monkeypatch.setattr(
        runtime,
        "pipeline",
        lambda: SimpleNamespace(
            run=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("SOCIAL/META direct should not call LLM"))
        ),
    )

    soc_8 = generation.generate_turn(
        "Cảm ơn Lumi nhé!",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=8,
        operation="ASK",
    )
    assert soc_8.rendered["status"] == "answered"
    assert soc_8.rendered["claims"][0]["basis"] == "general"
    assert "em" in soc_8.rendered["claims"][0]["text"]

    soc_11 = generation.generate_turn(
        "Em hiểu rồi, cảm ơn!",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=11,
        operation="ASK",
    )
    assert "bạn" in soc_11.rendered["claims"][0]["text"]

    meta_8 = generation.generate_turn(
        "Bạn tên gì?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=7,
        operation="ASK",
    )
    assert "Lumi là Trợ lý" in meta_8.rendered["claims"][0]["text"]
    assert "Em có thể" in meta_8.rendered["claims"][0]["text"]


def test_llm_router_recap_enforces_fail_closed_sources(tmp_path, monkeypatch):
    kept = _grant("kept")
    revoked_sid = "revoked-sid"
    scope = _snapshot(kept)
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    seen_specs: list[str] = []

    def fake_run(spec, _task_in, _ev, **_kw):
        seen_specs.append(spec.name)
        if spec.name == "qa.plan":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Tổng kết lại buổi học vừa rồi",
                    "intent": "RECAP",
                    "needs_retrieval": False,
                    "sub_queries": [],
                    "needs_bridge": False,
                    "directive": "default",
                },
            )
        assert spec.name == "qa.recap"
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={"claims": [{"text": "Buổi học vừa trao đổi về định luật làm nguội."}]},
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    res = generation.generate_turn(
        "Nhớ lại xem vừa rồi mình trao đổi gì",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        history=[{"role": "user", "content": "Tóm tắt mục 1.1.2"}, {"role": "assistant", "content": "Newton..."}],
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
        history_source_ids=frozenset({kept.source_id, revoked_sid}),
    )
    assert seen_specs == ["qa.plan", "qa.recap"]
    assert res.rendered["_required_sources"] == [kept.source_id]
    assert res.rendered["claims"][0]["label"] == RECAP_LABEL


def test_c4_quick_qa_tightening_only_and_directive_bypasses_cache(tmp_path, monkeypatch):
    grant = _grant("doc1")
    scope = _snapshot(grant)
    text = (
        "Phương trình vi phân tuyến tính cấp hai y'' + 4y' + 3y = 0 giải bằng phương trình đặc trưng. "
        "Định luật Newton về làm lạnh có phương trình T' = k(T - T_{const})."
    )
    runtime = RagRuntime(
        Settings(ai_environment="local_dev", ai_index_root=tmp_path, ai_qa_judge_enabled=False)
    )
    runtime.store_canonical_records(grant.document_version_id, [_record(text, grant)])

    calls: list[tuple[str, dict]] = []

    def fake_run(spec, task_in, evidence, **_kw):
        calls.append((spec.name, task_in))
        if spec.name == "qa.plan":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Giải y'' + 4y' + 3y = 0",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                    "sub_queries": [],
                    "needs_bridge": False,
                    "directive": "simplify",
                },
            )
        if spec.name == "qa.expand_query":
            return TaskResult(spec.name, spec.version, ok=True, value={"queries": []})
        assert spec.name == "qa.quick"
        quote = evidence[0]["text"]
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Dùng $$ T' = k(T - T_{const}) $$ theo tài liệu.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": evidence[0]["id"],
                                "source_id": grant.source_id,
                                "quote": quote,
                                "source_spans": [{"start": 0, "end": len(quote), "page": 9}],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_a: iter(()))

    # 1) Concrete exercise in QUICK_QA must keep guidance_only=True even if router suggests simplify.
    ex_res = generation.generate_turn(
        "Giải giúp mình y'' + 4y' + 3y = 0",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
    )
    quick_tasks = [t for name, t in calls if name == "qa.quick"]
    assert quick_tasks[-1]["guidance_only"] is True
    assert "step" not in ex_res.rendered
    assert "$T' = k(T - T_{const})$" in ex_res.rendered["claims"][0]["text"]

    # 2) Directive turns ("simplify", "example_from_doc") pass directive to qa.quick and bypass cache hits.
    cache_hits = 0

    class _MockCache:
        def get(self, _k):
            nonlocal cache_hits
            cache_hits += 1
            return {}

        def set(self, _k, _v):
            raise AssertionError("directive != default should not write default answer cache")

    monkeypatch.setattr(runtime, "answer_cache", lambda: _MockCache())
    calls.clear()
    generation.generate_turn(
        "Khó hiểu quá, giải thích định luật làm lạnh Newton dễ hiểu hơn",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=None,
        config=TutorConfig(),
        grade=8,
        operation="ASK",
    )
    quick_simplify = [t for name, t in calls if name == "qa.quick"]
    assert quick_simplify[-1]["directive"] == "simplify"
    assert cache_hits == 0


def test_p1_soft_landing_uses_grade_band_pronouns():
    from app.modules.tutor.soft_landing import _build_soft_landing_pointer

    grant = _grant("doc1")
    text = (
        "Định luật Newton về sự làm lạnh phát biểu tốc độ thay đổi nhiệt độ tỉ lệ với "
        "hiệu số nhiệt độ vật và nhiệt độ môi trường xung quanh."
    )
    ev = [
        {
            "id": "S1",
            "title": "Chương 1",
            "text": text,
            "record": {
                **_record(text, grant),
                "_retrieval_arms": ["dense", "lexical"],
            },
        }
    ]
    ptr_thcs = _build_soft_landing_pointer(
        "Định luật Newton làm lạnh phát biểu thế nào?",
        ev,
        intent="DOC_QUESTION",
        grade=8,
    )
    assert ptr_thcs is not None
    txt_8 = ptr_thcs["claims"][0]["text"]
    assert "Tài liệu lớp chưa đủ căn cứ" in txt_8
    assert "Lumi" in txt_8 and "của em" in txt_8

    ptr_thpt = _build_soft_landing_pointer(
        "Định luật Newton làm lạnh phát biểu thế nào?",
        ev,
        intent="DOC_QUESTION",
        grade=11,
    )
    assert ptr_thpt is not None
    txt_11 = ptr_thpt["claims"][0]["text"]
    assert "Tài liệu lớp chưa đủ căn cứ" in txt_11
    assert "mình" in txt_11 and "của bạn" in txt_11


def test_simplify_followup_forces_fresh_retrieval_even_when_condense_returns_false_and_general_on(
    tmp_path, monkeypatch
):
    grant = _grant("doc1")
    scope = _snapshot(grant)
    text = (
        "Mục 1.1.2 quá trình làm nguội: Theo định luật Newton về sự làm lạnh, "
        "tốc độ thay đổi nhiệt độ tỉ lệ với hiệu số nhiệt độ vật T và nhiệt độ môi trường T_{const}."
    )
    runtime = RagRuntime(
        Settings(ai_environment="local_dev", ai_index_root=tmp_path, ai_qa_judge_enabled=False)
    )
    runtime.store_canonical_records(grant.document_version_id, [_record(text, grant)])

    seen: list[tuple[str, dict, list[dict]]] = []

    def fake_run(spec, task_in, evidence, **_kw):
        seen.append((spec.name, task_in, list(evidence)))
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Giải thích đơn giản hơn mục 1.1.2 quá trình làm nguội",
                    "intent": "GENERAL",
                    "needs_retrieval": False,
                },
            )
        if spec.name == "qa.expand_query":
            return TaskResult(spec.name, spec.version, ok=True, value={"queries": []})
        assert spec.name == "qa.quick"
        assert evidence
        quote = evidence[0]["text"]
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Nhiệt độ vật giảm dần tới nhiệt độ môi trường T_{const}.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": evidence[0]["id"],
                                "source_id": grant.source_id,
                                "quote": quote,
                                "source_spans": [{"start": 0, "end": len(quote), "page": 9}],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_a: iter(()))

    res = generation.generate_turn(
        "Khó hiểu quá, giải thích đơn giản hơn",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        history=[
            {"role": "user", "content": "Tóm tắt mục 1.1.2 quá trình làm nguội"},
            {"role": "assistant", "content": "Định luật Newton về sự làm lạnh..."},
        ],
        runtime=runtime,
        database=None,
        config=TutorConfig(allow_general_knowledge=True),
        grade=10,
        operation="ASK",
    )
    assert res.rendered["status"] == "answered"
    quick_calls = [(task, ev) for name, task, ev in seen if name == "qa.quick"]
    assert len(quick_calls) == 1
    assert quick_calls[0][0]["directive"] == "simplify"
    assert quick_calls[0][1]
