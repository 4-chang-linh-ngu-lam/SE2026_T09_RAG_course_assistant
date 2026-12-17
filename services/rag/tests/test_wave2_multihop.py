"""Wave 2 RAG unit tests: multi-hop guards, deterministic split, interleave, and follow-up tasks."""
from __future__ import annotations

import json
from types import SimpleNamespace

from rag.generation.pipeline import TaskResult
from rag.generation.registry import catalog
from rag.generation.tasks.qa.condense import CONDENSE, PLAN, PLAN_VERSION, condense
from rag.generation.tasks.qa.expand import (
    EVIDENCE_FOLLOWUP,
    EXPAND_QUERY,
    FOLLOWUP_VERSION,
    evidence_followup,
    expand_query,
)
from rag.retrieval.multihop import (
    check_branch_coverage,
    deterministic_sub_queries,
    interleave_multi_query_records,
    is_exercise_query,
    is_usable_sub_query,
    needs_bridge_check,
    needs_query_normalization,
    query_anchor_terms,
)


def test_exercise_lock_and_deterministic_comparison_splits():
    assert is_exercise_query("Tìm x và y biết x+y=10, x-y=2") is True
    assert is_exercise_query("Cho tam giác ABC và đường cao AH, chứng minh AB^2 = BH.BC") is True

    assert is_exercise_query("So sánh nguyên phân và giảm phân") is False
    assert is_exercise_query("So sánh cách giải phương trình bậc nhất và phương trình bậc hai") is False
    assert is_exercise_query("Kim loại ở ô số 11 tác dụng với nước tạo ra gì?") is False
    assert is_exercise_query("Nguyên tố có Z = 11 tác dụng với nước tạo ra gì?") is False

    assert deterministic_sub_queries("So sánh nguyên phân và giảm phân") == (
        "nguyên phân",
        "giảm phân",
    )
    assert deterministic_sub_queries("so sanh nguyen phan va giam phan") == (
        "nguyen phan",
        "giam phan",
    )
    assert deterministic_sub_queries(
        "Điểm giống và khác nhau giữa nguyên phân và giảm phân là gì?"
    ) == ("nguyên phân", "giảm phân")
    assert deterministic_sub_queries("Nguyên phân là gì? Giảm phân xảy ra ở đâu?") == (
        "Nguyên phân là gì",
        "Giảm phân xảy ra ở đâu",
    )

    assert deterministic_sub_queries("Điểm giống và khác nhau là gì?") == ()
    assert deterministic_sub_queries("Tìm x và y biết x+y=10, x-y=2") == ()
    assert (
        deterministic_sub_queries(
            "Kim loại ở ô số 11 là gì? Nó tác dụng với nước tạo ra gì?"
        )
        == ()
    )


def test_bridge_detection_and_chemical_symbol_anchoring():
    assert needs_bridge_check("Kim loại ở ô số 11 tác dụng với nước tạo ra gì?") is True
    assert needs_bridge_check("kim loai o o so 11 tac dung voi nuoc tao ra gi?") is True
    assert needs_bridge_check("Nguyên tố có Z = 11 tác dụng với nước tạo ra gì?") is True
    assert (
        needs_bridge_check(
            "Sản phẩm thu được khi đốt lưu huỳnh tác dụng với dung dịch kiềm tạo ra gì?"
        )
        is True
    )
    assert needs_bridge_check("Tác giả của Truyện Kiều sinh năm nào?") is True
    assert (
        needs_bridge_check("Bào quan đảm nhiệm hô hấp tế bào có cấu tạo gồm những phần nào?")
        is True
    )
    assert (
        needs_bridge_check("Kim loại ở ô số 11 là gì? Nó tác dụng với nước tạo ra gì?")
        is True
    )

    assert needs_bridge_check("Liên kết ion là gì?") is False
    assert needs_bridge_check("Giải phương trình x^2 - 5x + 6 = 0") is False

    chem_terms = query_anchor_terms("Phản ứng của Na và Cl với H2O tạo NaOH")
    assert {"na", "cl", "h2o", "naoh"} <= chem_terms

    anchors = (
        "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
        "Trong bảng tuần hoàn, ô số 11 là nguyên tố Natri (Na).",
    )
    assert is_usable_sub_query("Natri Na tác dụng với nước", anchors) is True
    assert is_usable_sub_query("Thủ đô của Ai Cập cổ đại là gì?", anchors) is False


def test_interleave_multi_query_and_branch_coverage():
    branch_a = [
        {"id": "a1", "source_id": "doc1", "text": "Nguyên phân tạo hai tế bào con."},
        {"id": "a2", "source_id": "doc1", "text": "Nguyên phân giữ nguyên bộ nhiễm sắc thể."},
    ]
    branch_b = [
        {"id": "b1", "source_id": "doc2", "text": "Giảm phân tạo bốn giao tử đơn bội."},
        {"id": "a1", "source_id": "doc1", "text": "Nguyên phân tạo hai tế bào con."},
    ]
    merged = interleave_multi_query_records([branch_a, branch_b], per_source=1, limit=3)
    assert [r["id"] for r in merged] == ["a1", "b1"]

    uncovered = check_branch_coverage(
        ["nguyên phân", "giảm phân"],
        [branch_a, []],
    )
    assert uncovered == ["giảm phân"]


def test_condense_and_evidence_followup_contracts_and_registry():
    entries = {(item["name"], item["version"]) for item in catalog()}
    assert ("qa.condense", "qa-condense-2") in entries
    assert ("qa.plan", PLAN_VERSION) in entries
    assert ("qa.evidence_followup", FOLLOWUP_VERSION) in entries
    assert CONDENSE.max_new_tokens == 200
    assert PLAN.max_new_tokens == 320

    # PLAN.validate enforces Exercise Lock on sub_queries even if model proposed splitting.
    validated_exercise = PLAN.validate(
        {
            "standalone_question": "Tìm x và y biết x+y=10, x-y=2",
            "intent": "EXERCISE_HELP",
            "needs_retrieval": True,
            "sub_queries": ["Tìm x biết x+y=10", "Tìm y biết x-y=2"],
            "needs_bridge": True,
        },
        {"question": "Tìm x và y biết x+y=10, x-y=2"},
        [],
    )
    assert validated_exercise["sub_queries"] == []
    assert validated_exercise["needs_bridge"] is False

    # force=True & include_plan=True invokes qa.plan even with empty history.
    seen_inputs = []

    def fake_run(spec, task_input, _evidence, **_kwargs):
        seen_inputs.append((spec.name, task_input))
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "standalone_question": task_input["question"],
                "intent": "DOC_QUESTION",
                "needs_retrieval": True,
                "sub_queries": ["nguyên phân", "giảm phân"],
                "needs_bridge": False,
            },
        )

    plan_res = condense(
        SimpleNamespace(run=fake_run),
        "Nguyên phân có đặc điểm gì, và giảm phân khác ở điểm nào?",
        [],
        force=True,
        include_plan=True,
    )
    assert seen_inputs[0] == (
        "qa.plan",
        {
            "question": "Nguyên phân có đặc điểm gì, và giảm phân khác ở điểm nào?",
            "history": [],
        },
    )
    assert plan_res["sub_queries"] == ["nguyên phân", "giảm phân"]
    assert CONDENSE.name == "qa.condense" and PLAN.name == "qa.plan"

    # EVIDENCE_FOLLOWUP validation grounds bridge queries and omits resolved_entity plaintext.
    evidence = [
        {"id": "S1", "text": "Trong bảng tuần hoàn hóa học, nguyên tố ở ô số 11 là Natri (Na)."}
    ]
    task_in = {
        "question": "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
        "prior_queries": ["Kim loại ở ô số 11 tác dụng với nước tạo ra gì?"],
        "missing_aspects": [],
    }
    schema_str = json.dumps(EVIDENCE_FOLLOWUP.build_schema(task_in, evidence))
    assert "resolved_entity" in schema_str and "sufficient" in schema_str

    validated_followup = EVIDENCE_FOLLOWUP.validate(
        {
            "resolved_entity": "Natri (Na)",
            "queries": [
                "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
                "Natri Na tác dụng với nước",
                "Thủ đô của Ai Cập cổ đại là gì?",
            ],
            "sufficient": False,
        },
        task_in,
        evidence,
    )
    assert validated_followup == {"queries": ["Natri Na tác dụng với nước"], "sufficient": False}
    assert "resolved_entity" not in validated_followup

    validated_sufficient = EVIDENCE_FOLLOWUP.validate(
        {
            "resolved_entity": "Natri (Na)",
            "queries": ["Natri Na tác dụng với nước"],
            "sufficient": True,
        },
        task_in,
        evidence,
    )
    assert validated_sufficient == {"queries": [], "sufficient": True}

    def fake_followup_run(spec, _task_input, _ev, **_kwargs):
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "resolved_entity": "Natri (Na)",
                "queries": ["Natri Na tác dụng với nước"],
                "sufficient": False,
            },
        )

    helper_out = evidence_followup(
        SimpleNamespace(run=fake_followup_run),
        task_in["question"],
        evidence,
        prior_queries=task_in["prior_queries"],
    )
    assert helper_out["queries"] == ["Natri Na tác dụng với nước"]
    assert "resolved_entity" not in helper_out


def test_query_normalization_gate_and_optional_normalized_query():
    # Clean accented Vietnamese or concrete exercises do NOT trigger extra planner normalization calls.
    assert needs_query_normalization("Liên kết cộng hóa trị là gì?") is False
    assert needs_query_normalization("Giải thích phương trình đặc trưng là gì?") is False
    assert needs_query_normalization("Giai pt x^2 - 5x + 6 = 0") is False
    # Unaccented/slang Vietnamese queries DO trigger normalization.
    assert needs_query_normalization("Phuong trinh vi phan tuyen tinh la gi") is True
    assert needs_query_normalization("giai thich ntn ve dao ham?") is True
    assert needs_query_normalization("pt nay ko giai dc a") is True

    # qa.plan accepts optional normalized_query and remains backward-compatible when omitted.
    def fake_plan_norm(spec, _task_in, _ev, **_kw):
        assert spec.name == "qa.plan"
        val = spec.validate(
            {
                "standalone_question": "Phuong trinh vi phan tuyen tinh la gi?",
                "intent": "DOC_QUESTION",
                "needs_retrieval": True,
                "sub_queries": [],
                "needs_bridge": False,
                "normalized_query": "Phương trình vi phân tuyến tính là gì?",
            },
            {"question": "Phuong trinh vi phan tuyen tinh la gi"},
            [],
        )
        return TaskResult(spec.name, spec.version, ok=True, value=val)

    norm_res = condense(
        SimpleNamespace(run=fake_plan_norm),
        "Phuong trinh vi phan tuyen tinh la gi",
        [],
        force=True,
        include_plan=True,
    )
    assert norm_res["normalized_query"] == "Phương trình vi phân tuyến tính là gì?"

    def fake_expand_norm(spec, task_in, _ev, **_kw):
        assert spec.name == "qa.expand_query"
        val = spec.validate(
            {
                "queries": ["phương trình vi phân tuyến tính"],
                "normalized_query": "Phương trình vi phân tuyến tính",
            },
            task_in,
            [],
        )
        return TaskResult(spec.name, spec.version, ok=True, value=val)

    exp_res = expand_query(
        SimpleNamespace(run=fake_expand_norm),
        "pt vi phan tuyen tinh la gi",
    )
    assert exp_res["queries"] == ["phương trình vi phân tuyến tính"]
    assert exp_res["normalized_query"] == "Phương trình vi phân tuyến tính"

