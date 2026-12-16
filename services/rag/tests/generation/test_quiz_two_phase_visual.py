"""Two-phase Engine-First visual generation, matrix visual_mode controls, and solution visuals."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FakeGenerator, make_record

from rag.generation import registry
from rag.generation.contracts.errors import ContractError
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.tasks.quiz import items, review, visual_plan
from rag.generation.tasks.quiz.blueprint import (
    fill_blueprint,
    parse_quiz_spec,
    visual_affinity_score,
)
from rag.generation.tasks.quiz.job import generate_item, regenerate, run_job
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units
from rag.generation.tasks.quiz.preflight import analyze_coverage
from rag.visual import public_visual_block

SERVICES_ROOT = Path(__file__).resolve().parents[3]


def _tokens(text: str) -> int:
    return len(text) // 4 + 1


def _quotes(schema: dict) -> list[str]:
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if "enum" in node and node.get("maxLength") == 160:
                found.extend(node["enum"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return found


def _pick(schema: dict, fragment: str) -> str:
    return next(q for q in _quotes(schema) if fragment in q)


@pytest.mark.unit
def test_lazy_sympy_preserved_across_two_phase_quiz_modules():
    env = {**os.environ, "PYTHONPATH": str(SERVICES_ROOT)}
    code = (
        "import sys, rag.visual, rag.generation.tasks.quiz.visual_plan, "
        "rag.generation.tasks.quiz.tables, rag.generation.tasks.quiz.checks, "
        "rag.generation.tasks.quiz.items, rag.generation.tasks.quiz.verify, "
        "rag.generation.tasks.quiz.job; "
        "assert 'sympy' not in sys.modules, 'sympy leaked at import'; "
        "print('LAZY_SYMPY_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(SERVICES_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "LAZY_SYMPY_OK" in proc.stdout


@pytest.mark.unit
def test_registry_registers_visual_plan():
    assert registry.get("quiz.visual_plan").version == visual_plan.VISUAL_PLAN_VERSION
    assert "quiz.visual_plan" in {s["name"] for s in registry.catalog()}


@pytest.mark.unit
def test_parse_quiz_spec_visual_mode_and_rejects_options_4():
    base = {
        "class_id": "c-1",
        "purpose": "ASSESSMENT_DRAFT",
        "grade": 12,
        "subject": "Toán học",
        "language": "vi",
        "scope": [{"document_version_id": "v-1", "section_paths": []}],
        "matrix": [
            {"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1},
            {"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 1, "visual_mode": "prefer"},
            {"section": "Chương 1", "type": "true_false_4", "level": "hieu", "count": 1, "visual_mode": "required"},
            {"section": "Chương 1", "type": "short_essay", "level": "van_dung", "count": 1, "visual_mode": "off"},
        ],
    }
    spec = parse_quiz_spec(base)
    assert [row.visual_mode for row in spec.matrix] == ["auto", "prefer", "required", "off"]

    for bad in ("options_4", "always", 123):
        bad_spec = {
            **base,
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1, "visual_mode": bad}],
        }
        with pytest.raises(ValueError, match="matrix_visual_mode"):
            parse_quiz_spec(bad_spec)


@pytest.mark.unit
def test_fill_blueprint_prioritizes_visualizable_units_for_prefer_and_required():
    plain_text = "Khái niệm tổng quát về quy tắc tính toán cơ bản và các ký hiệu quy ước trong chương mở đầu."
    math_text = "Khảo sát hàm số bậc ba và lập bảng biến thiên tìm điểm cực đại, cực tiểu và khoảng đồng biến."
    kus = build_knowledge_units(
        [
            make_record(plain_text, section_path=("Chương 1", "Bài 1"), record_id="plain"),
            make_record(math_text, section_path=("Chương 1", "Bài 2"), record_id="math", offset=300),
        ],
        count_tokens=_tokens,
        max_tokens=400,
    )
    facts_by_ku = {
        kus[0].id: [
            {"id": "f-p1", "statement": "Quy ước ký hiệu cơ bản.", "kind": "definition", "level_hint": "hieu"},
            {"id": "f-p2", "statement": "Tính chất mở đầu.", "kind": "property", "level_hint": "hieu"},
        ],
        kus[1].id: [
            {"id": "f-m1", "statement": "Bảng biến thiên chỉ ra điểm cực đại và đồng biến của hàm số.", "kind": "property", "level_hint": "hieu"},
        ],
    }
    assert visual_affinity_score("math", math_text) > visual_affinity_score("math", plain_text)

    for mode in ("required", "prefer"):
        spec = parse_quiz_spec(
            {
                "class_id": "cls-prio",
                "purpose": "ASSESSMENT_DRAFT",
                "grade": 12,
                "subject": "Toán học",
                "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
                "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 1, "visual_mode": mode}],
            }
        )
        for seed in (1, 7, 42):
            plan = fill_blueprint(spec, kus, facts_by_ku, seed=seed)
            assert plan["slots"][0]["ku_id"] == kus[1].id
            assert plan["slots"][0]["fact_ids"] == ["f-m1"]
            assert plan["slots"][0]["visual_mode"] == mode


@pytest.mark.unit
def test_preflight_adds_planner_cost_for_prefer_and_required_math_chem_rows():
    rec = make_record(" ".join(["Khảo sát sự biến thiên và vẽ đồ thị hàm số bậc ba."] * 5), section_path=("Chương 1",))
    kus = build_knowledge_units([rec], count_tokens=_tokens, max_tokens=450)
    spec_auto = parse_quiz_spec(
        {
            "class_id": "c-pf",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 2, "visual_mode": "auto"}],
        }
    )
    spec_req = parse_quiz_spec(
        {
            "class_id": "c-pf",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 2, "visual_mode": "required"}],
        }
    )
    spec_hist = parse_quiz_spec(
        {
            "class_id": "c-pf",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Lịch sử",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 2, "visual_mode": "required"}],
        }
    )
    rep_auto = analyze_coverage(spec_auto, kus, {})
    rep_req = analyze_coverage(spec_req, kus, {})
    rep_hist = analyze_coverage(spec_hist, kus, {})
    assert rep_auto["rows"][0]["visual_mode"] == "auto"
    assert rep_req["rows"][0]["visual_mode"] == "required"
    assert rep_req["rows"][0]["estimated_item_calls"] == rep_auto["rows"][0]["estimated_item_calls"] + 2
    assert rep_hist["rows"][0]["estimated_item_calls"] == rep_auto["rows"][0]["estimated_item_calls"]


@pytest.mark.unit
def test_build_planned_visual_block_variants_and_readability_gate():
    plot_blk = visual_plan.build_planned_visual_block(
        {
            "kind": "function_plot",
            "function_class": "rat_11",
            "expr": "(2*x + 1)/(x - 1)",
            "hide_asymptotes": True,
            "hide_guides": True,
            "caption": "Đồ thị giải thích",
        },
        placement="solution",
    )
    assert plot_blk["placement"] == "solution"
    assert plot_blk["spec"]["view"] == {"asymptotes": False, "guides": False}
    assert plot_blk["computed"]["asymptotes"] == []

    sign_blk = visual_plan.build_planned_visual_block(
        {
            "kind": "variation_table",
            "function_class": "poly3",
            "expr": "x^3 - 3*x + 2",
            "sign_only": True,
            "fn": "f",
            "caption": "",
        }
    )
    assert sign_blk["computed"]["rows"] == ["sign"]
    assert sign_blk["computed"]["fn"] == "f"

    manual_blk = visual_plan.build_planned_visual_block(
        {
            "kind": "variation_table",
            "table": {
                "xs": ["-inf", "0", "+inf"],
                "signs": ["+", "+"],
                "marks": ["", "0", ""],
                "ys": ["-inf", "1", "+inf"],
                "sign_only": False,
            },
            "caption": "",
        }
    )
    assert manual_blk["computed"].get("fn") == "f"
    assert manual_blk["spec"]["manual"]["xs"] == ["-inf", "0", "+inf"]

    exp_chem = visual_plan.build_planned_visual_block(
        {"kind": "chem_structure", "dict_id": "chem:lactic_acid", "style": "expanded", "caption": ""}
    )
    ske_chem = visual_plan.build_planned_visual_block(
        {"kind": "chem_structure", "dict_id": "chem:ethanol", "style": "skeletal", "caption": ""}
    )
    assert exp_chem["spec"]["style"] == "expanded" and len(exp_chem["computed"]["atoms"]) == 12
    assert ske_chem["spec"]["style"] == "skeletal"

    nice_plot = visual_plan.build_planned_visual_block(
        {"kind": "function_plot", "function_class": "poly3", "expr": "x^3 - 3*x + 2", "caption": ""}
    )
    visual_plan._check_math_readability(nice_plot)

    for bad_expr in ("x^3 - 5*x", "x^3 - 9*x^2 + 15*x - 20"):
        ugly = visual_plan.build_planned_visual_block(
            {"kind": "function_plot", "function_class": "poly3", "expr": bad_expr, "caption": ""}
        )
        with pytest.raises(ContractError, match="visual_unreadable_values"):
            visual_plan._check_math_readability(ugly)


@pytest.mark.unit
def test_plan_visual_retries_unreadable_function_or_required_refusal():
    rec = make_record("Hàm số bậc ba có hai điểm cực trị khi đạo hàm đổi dấu hai lần.", section_path=("Chương 1",))
    kus = build_knowledge_units([rec], count_tokens=_tokens, max_tokens=400)
    plan_calls: list[dict] = []

    def respond(task, payload, schema, call):
        assert task == "quiz.visual_plan"
        plan_calls.append(call)
        if len(plan_calls) == 1:
            return {
                "use_visual": False,
                "placement": "stem",
                "pedagogy_focus": "",
                "visual": None,
            }
        return {
            "use_visual": True,
            "placement": "stem",
            "pedagogy_focus": "Tìm cực trị từ đồ thị",
            "visual": {
                "kind": "function_plot",
                "function_class": "poly3",
                "expr": "x^3 - 3*x + 2",
                "caption": "Đồ thị hàm số",
            },
        }

    pipe = GroundedTaskPipeline(FakeGenerator(respond))
    res = visual_plan.plan_visual(
        pipe,
        domain="math",
        item_type="single_choice",
        level="hieu",
        grade=12,
        subject="Toán học",
        language="vi",
        explanations=True,
        visual_mode="required",
        facts=[{"statement": "Hàm số bậc ba có cực trị.", "kind": "property"}],
        evidence=[kus[0].evidence()],
        seed=5,
    )
    assert res.ok and res.attempts == 2
    assert "RETRY FEEDBACK:" in plan_calls[1]["system"]
    assert res.value["function_expr"] == "x^3 - 3*x + 2"
    assert res.value["variant_exprs"]  # single_choice stem gets function_variants hints


class _CeilingGenerator(FakeGenerator):
    output_ceiling = 768


@pytest.mark.unit
def test_two_phase_single_choice_math_within_output_ceiling():
    text = (
        "Hàm số bậc ba có cực đại và cực tiểu khi phương trình đạo hàm y' = 0 có hai nghiệm phân biệt."
    )
    kus = build_knowledge_units([make_record(text)], count_tokens=_tokens, max_tokens=400)

    def respond(task, payload, schema, call):
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Hàm bậc ba có hai cực trị khi y' = 0 có hai nghiệm phân biệt.",
                        "kind": "property",
                        "level_hint": "hieu",
                        "quotes": [{"id": "S1", "quote": _pick(schema, "Hàm số bậc ba")}],
                    }
                ]
            }
        if task == "quiz.visual_plan":
            return {
                "use_visual": True,
                "placement": "stem",
                "pedagogy_focus": "Đọc giá trị cực đại trên đồ thị",
                "visual": {
                    "kind": "function_plot",
                    "function_class": "poly3",
                    "expr": "x^3 - 3*x + 2",
                    "caption": "Đồ thị hàm số bậc ba",
                },
            }
        if task == "quiz.item.single_choice":
            # Phase 2 receives pre-computed facts & distractor hints, and does NOT emit `visual`
            assert "visual" not in schema["properties"]
            assert payload["planned_figure"]["kind"] == "function_plot"
            assert payload["planned_figure"]["facts"]
            assert payload["planned_figure"]["distractor_function_candidates"]
            assert call["max_new_tokens"] == 640
            return {
                "stem": "Quan sát đồ thị sau. Giá trị cực đại của hàm số đã cho bằng bao nhiêu?",
                "correct_answer": "$4$",
                "distractors": [
                    {"text": "$0$", "misconception": "nhầm với cực tiểu"},
                    {"text": "$-1$", "misconception": "nhầm hoành độ cực đại"},
                    {"text": "$1$", "misconception": "nhầm hoành độ cực tiểu"},
                ],
                "explanation": "Từ đồ thị ta thấy hàm số đạt cực đại tại $x = -1$ với $y_{CĐ} = 4$.",
                "evidence": [{"id": "S1", "quote": _pick(schema, "Hàm số bậc ba")}],
            }
        if task == "quiz.verify_item":
            assert payload["question"]["figure"]
            return {"key_verdicts": ["entailed"], "distractor_verdicts": ["contradicted"] * 3}
        if task == "quiz.solver":
            assert payload["question"]["figure"]
            opts = payload["question"]["options"]
            return {"choice": next(o["label"] for o in opts if o["text"] == "$4$")}
        raise AssertionError(f"unexpected task {task}")

    gen = _CeilingGenerator(respond)
    spec = parse_quiz_spec(
        {
            "class_id": "cls-2p",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [
                {"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 1, "visual_mode": "required"}
            ],
        }
    )
    job = run_job(GroundedTaskPipeline(gen), spec, kus, job_id="job-2p-math", verify="batched")
    assert job["status_counts"] == {"PASSED": 1}
    draft = job["drafts"][0]
    assert draft["flags"] == []
    assert [b["kind"] for b in draft["item"]["blocks"]] == ["function_plot"]
    tasks_ran = [r["task"] for r in draft["generation_records"]]
    assert "quiz.visual_plan" in tasks_ran and "quiz.item.single_choice" in tasks_ran


@pytest.mark.unit
@pytest.mark.parametrize("verify_mode", ["batched", "full"])
def test_two_phase_true_false_4_passes_support_verifier_with_figure(verify_mode):
    text = "Hàm số bậc ba đồng biến trên khoảng có đạo hàm dương và nghịch biến trên khoảng có đạo hàm âm."
    kus = build_knowledge_units([make_record(text)], count_tokens=_tokens, max_tokens=400)

    def respond(task, payload, schema, call):
        if task == "quiz.visual_plan":
            return {
                "use_visual": True,
                "placement": "stem",
                "pedagogy_focus": "Nhận xét đồng biến, nghịch biến và cực trị qua BBT",
                "visual": {
                    "kind": "variation_table",
                    "function_class": "poly3",
                    "expr": "x^3 - 3*x + 2",
                    "caption": "Bảng biến thiên hàm bậc ba",
                },
            }
        if task == "quiz.item.true_false_4":
            q = _pick(schema, "Hàm số bậc ba")
            return {
                "context": "Cho hàm số có bảng biến thiên sau.",
                "explanation": "Đối chiếu bảng biến thiên để xét từng mệnh đề.",
                "statements": [
                    {"text": "Hàm số đồng biến trên khoảng $(-\\infty; -1)$.", "truth": True, "evidence": [{"id": "S1", "quote": q}]},
                    {"text": "Hàm số đạt cực đại tại $x = -1$.", "truth": True, "evidence": [{"id": "S1", "quote": q}]},
                    {"text": "Hàm số nghịch biến trên khoảng $(1; +\\infty)$.", "truth": False, "perturbation": "relation_reverse", "evidence": [{"id": "S1", "quote": q}]},
                    {"text": "Hàm số có giá trị cực tiểu bằng $4$.", "truth": False, "perturbation": "number_change", "evidence": [{"id": "S1", "quote": q}]},
                ],
            }
        if task == "quiz.verify_item":
            assert payload["question"]["figure"]
            return {"statement_verdicts": ["entailed", "entailed", "contradicted", "contradicted"]}
        if task == "judge.entailment":
            assert payload.get("figure")
            stmt = payload["statement"]
            if "nghịch biến trên khoảng $(1;" in stmt or "cực tiểu bằng $4$" in stmt:
                return {"verdict": "contradicted"}
            return {"verdict": "entailed"}
        if task == "quiz.solver":
            assert payload["question"]["figure"]
            return {"answers": [True, True, False, False]}
        raise AssertionError(f"unexpected task {task}")

    spec = parse_quiz_spec(
        {
            "class_id": "cls-tf4",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "true_false_4", "level": "hieu", "count": 1, "visual_mode": "prefer"}],
        }
    )
    facts = [{"id": "f1", "statement": text, "kind": "property", "level_hint": "hieu"}]
    slot = {"slot_id": "r0-0", "row_index": 0, "type": "true_false_4", "level": "hieu", "fact_ids": ["f1"], "seed": 13, "visual_mode": "prefer"}
    draft = generate_item(GroundedTaskPipeline(FakeGenerator(respond)), spec, slot, kus[0], facts, job_id=f"tf4-{verify_mode}", verify=verify_mode)
    assert draft["status"] == review.PASSED and draft["flags"] == []


@pytest.mark.unit
def test_two_phase_short_answer_chem_expanded_passes_visual_check():
    text = "Axit lactic là hợp chất tạp chức chứa một nhóm hidroxyl và một nhóm cacboxyl."
    kus = build_knowledge_units([make_record(text)], count_tokens=_tokens, max_tokens=400)

    def respond(task, payload, schema, call):
        if task == "quiz.visual_plan":
            return {
                "use_visual": True,
                "placement": "stem",
                "pedagogy_focus": "Tính phân tử khối từ công thức cấu tạo",
                "visual": {
                    "kind": "chem_structure",
                    "dict_id": "chem:lactic_acid",
                    "smiles": "",
                    "expected_formula": "C3H6O3",
                    "style": "expanded",
                    "caption": "Công thức cấu tạo",
                },
            }
        if task == "quiz.item.short_answer":
            assert payload["planned_figure"]["kind"] == "chem_structure"
            return {
                "stem": "Quan sát hình sau. Phân tử khối của hợp chất hữu cơ này bằng bao nhiêu?",
                "answer": {"kind": "number", "value": "90", "unit": "", "tolerance": 0, "computation": "3*12 + 6*1 + 3*16"},
                "explanation": "Từ công thức C3H6O3 tính được M = 90.",
                "evidence": [{"id": "S1", "quote": _pick(schema, "Axit lactic")}],
            }
        if task == "quiz.verify_item":
            assert payload["question"]["figure"]
            return {"key_verdict": "entailed"}
        if task == "quiz.solver":
            return {"answer": "90"}
        raise AssertionError(f"unexpected task {task}")

    spec = parse_quiz_spec(
        {
            "class_id": "cls-chem",
            "purpose": "PRACTICE",
            "grade": 11,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "short_answer", "level": "van_dung", "count": 1, "visual_mode": "required"}],
        }
    )
    facts = [{"id": "fc1", "statement": text, "kind": "property", "level_hint": "van_dung"}]
    slot = {"slot_id": "r0-0", "row_index": 0, "type": "short_answer", "level": "van_dung", "fact_ids": ["fc1"], "seed": 21, "visual_mode": "required"}
    draft = generate_item(GroundedTaskPipeline(FakeGenerator(respond)), spec, slot, kus[0], facts, job_id="chem-sa", verify="batched")
    assert draft["status"] == review.PASSED
    assert "key_number_not_in_source" not in draft["flags"]
    assert draft["item"]["blocks"][0]["spec"]["style"] == "expanded"


@pytest.mark.unit
def test_solution_placement_stays_self_contained_and_rejects_dangling_stem_ref():
    text = "Hàm số bậc ba $y = x^3 - 3x + 2$ đạt cực tiểu tại $x = 1$."
    kus = build_knowledge_units([make_record(text)], count_tokens=_tokens, max_tokens=400)

    def make_responder(*, dangling: bool):
        def respond(task, payload, schema, call):
            if task == "quiz.visual_plan":
                return {
                    "use_visual": True,
                    "placement": "solution",
                    "pedagogy_focus": "Kèm BBT ở lời giải giáo viên",
                    "visual": {
                        "kind": "variation_table",
                        "function_class": "poly3",
                        "expr": "x^3 - 3*x + 2",
                        "caption": "Bảng biến thiên minh họa lời giải",
                    },
                }
            if task == "quiz.item.single_choice":
                stem = (
                    "Quan sát đồ thị sau. Hàm số đạt cực tiểu tại điểm nào?"
                    if dangling
                    else "Cho hàm số $y = x^3 - 3x + 2$. Hàm số đạt cực tiểu tại điểm nào sau đây?"
                )
                return {
                    "stem": stem,
                    "correct_answer": "$x = 1$",
                    "distractors": [
                        {"text": "$x = -1$", "misconception": "nhầm cực đại"},
                        {"text": "$x = 0$", "misconception": "nhầm điểm uốn"},
                        {"text": "$x = 2$", "misconception": "nhầm giá trị"},
                    ],
                    "explanation": "Lập bảng biến thiên cho thấy hàm số đạt cực tiểu tại $x = 1$.",
                    "evidence": [{"id": "S1", "quote": _pick(schema, "Hàm số bậc ba")}],
                }
            if task == "quiz.verify_item":
                return {"key_verdicts": ["entailed"], "distractor_verdicts": ["contradicted"] * 3}
            if task == "quiz.solver":
                opts = payload["question"]["options"]
                return {"choice": next(o["label"] for o in opts if o["text"] == "$x = 1$")}
            raise AssertionError(f"unexpected task {task}")

        return respond

    spec = parse_quiz_spec(
        {
            "class_id": "cls-sol",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "hieu", "count": 1, "visual_mode": "prefer"}],
        }
    )
    facts = [{"id": "fs1", "statement": text, "kind": "property", "level_hint": "hieu"}]
    slot = {"slot_id": "r0-0", "row_index": 0, "type": "single_choice", "level": "hieu", "fact_ids": ["fs1"], "seed": 7, "visual_mode": "prefer"}

    ok_draft = generate_item(GroundedTaskPipeline(FakeGenerator(make_responder(dangling=False))), spec, slot, kus[0], facts, job_id="sol-ok", verify="batched")
    assert ok_draft["status"] == review.PASSED
    sol_blk = ok_draft["item"]["blocks"][0]
    assert sol_blk["placement"] == "solution"
    assert public_visual_block(sol_blk, audience="student") is None
    assert public_visual_block(sol_blk, audience="teacher") is not None

    bad_draft = generate_item(GroundedTaskPipeline(FakeGenerator(make_responder(dangling=True))), spec, slot, kus[0], facts, job_id="sol-bad", verify="batched")
    assert bad_draft["status"] == review.REJECTED_AUTO and bad_draft["error_code"] == "non_self_contained"


@pytest.mark.unit
def test_visual_mode_off_and_required_missing_fail_soft_plus_regenerate():
    math_text = "Khảo sát hàm số bậc ba có tối đa 2 điểm cực trị khi lập bảng biến thiên."
    kus = build_knowledge_units([make_record(math_text)], count_tokens=_tokens, max_tokens=400)

    def respond_off_and_fail(task, payload, schema, call):
        if task == "quiz.visual_plan":
            return {"use_visual": False, "placement": "stem", "pedagogy_focus": "", "visual": None}
        if task == "quiz.item.single_choice":
            assert "visual" not in schema["properties"]
            return {
                "stem": "Hàm số bậc ba có tối đa bao nhiêu điểm cực trị?",
                "correct_answer": "$2$ điểm cực trị",
                "distractors": [
                    {"text": "$3$ điểm cực trị", "misconception": "nhầm với bậc 4"},
                    {"text": "$4$ điểm cực trị", "misconception": "nhầm bậc phương trình"},
                    {"text": "$5$ điểm cực trị", "misconception": "đoán sai"},
                ],
                "explanation": "Đạo hàm là tam thức bậc hai nên có tối đa 2 nghiệm phân biệt.",
                "evidence": [{"id": "S1", "quote": _pick(schema, "Khảo sát hàm số")}],
            }
        raise AssertionError(f"unexpected task {task}")

    facts = [{"id": "f1", "statement": math_text, "kind": "property", "level_hint": "biet"}]

    # 1. visual_mode="off": never calls quiz.visual_plan, never attaches block even if item outputs visual
    spec_off = parse_quiz_spec(
        {
            "class_id": "cls-off",
            "purpose": "PRACTICE",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1, "visual_mode": "off"}],
        }
    )
    gen_off = FakeGenerator(respond_off_and_fail)
    draft_off = generate_item(
        GroundedTaskPipeline(gen_off),
        spec_off,
        {"slot_id": "r0-0", "row_index": 0, "type": "single_choice", "level": "biet", "fact_ids": ["f1"], "seed": 5, "visual_mode": "off"},
        kus[0],
        facts,
        job_id="off-1",
        verify="basic",
    )
    assert draft_off["status"] == review.PASSED
    assert all(c["task"] != "quiz.visual_plan" for c in gen_off.calls)
    assert "blocks" not in draft_off["item"]
    raw_with_visual = {
        **draft_off["item"],
        "evidence": [{"id": "S1", "quote": draft_off["item"]["evidence"][0]["quote"]}],
        "visual": {"kind": "variation_table", "function_class": "poly3", "expr": "x^3 - 3*x", "caption": ""},
    }
    stripped = items.validate(
        raw_with_visual,
        {"type": "single_choice", "level": "biet", "subject": "Toán học", "visual_mode": "off", "facts": facts},
        [kus[0].evidence()],
    )
    assert "blocks" not in stripped

    # 2. visual_mode="required" on History (no visual domain) or failed Phase 1 -> fail-soft FLAGGED with visual_requested_missing
    spec_hist = parse_quiz_spec(
        {
            "class_id": "cls-hist",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Lịch sử",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1, "visual_mode": "required"}],
        }
    )

    def respond_hist(task, payload, schema, call):
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Hàm số bậc ba có tối đa 2 điểm cực trị.",
                        "kind": "property",
                        "level_hint": "biet",
                        "quotes": [{"id": "S1", "quote": _pick(schema, "Khảo sát hàm số")}],
                    }
                ]
            }
        return respond_off_and_fail(task, payload, schema, call)

    job_hist = run_job(GroundedTaskPipeline(FakeGenerator(respond_hist)), spec_hist, kus, job_id="hist-req", verify="basic")
    assert job_hist["status_counts"] == {"FLAGGED": 1}
    assert "visual_requested_missing" in job_hist["drafts"][0]["flags"]
    assert "visual_requested_missing" in job_hist["exam_critic"]["warnings"]
    assert job_hist["exam_critic"]["visual_missing_slots"] == ["r0-0"]

    # 3. regenerate preserves visual_mode="required" from draft/spec
    marked = review.review(job_hist["drafts"][0], "regenerate", reviewer_id="teacher-1")
    spec_math_req = parse_quiz_spec(
        {
            "class_id": "cls-hist",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Toán học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1, "visual_mode": "required"}],
        }
    )
    gen_regen = FakeGenerator(respond_off_and_fail)
    fresh = regenerate(GroundedTaskPipeline(gen_regen), spec_math_req, marked, kus[0], facts, verify="basic")
    assert any(c["task"] == "quiz.visual_plan" for c in gen_regen.calls)
    assert fresh["visual_mode"] == "required"
    assert fresh["status"] == review.FLAGGED
    assert "visual_requested_missing" in fresh["flags"]
