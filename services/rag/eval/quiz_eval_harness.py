"""Reusable Quiz baseline & live evaluation harness.

Run from ``services/``:
    python -m rag.eval.quiz_eval_harness
    python -m rag.eval.quiz_eval_harness --json
    python -m rag.eval.quiz_eval_harness --live --model gpt-4o-mini
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rag.generation.contracts.errors import ContractError
from rag.generation.eval.metrics import quiz_report
from rag.generation.grounding.lexical import unsupported_numbers
from rag.generation.grounding.safe_math import (
    MathError,
    evaluate,
    normalize_latex_numeric,
)
from rag.generation.tasks.quiz import review, visual_check
from rag.generation.tasks.quiz.blueprint import (
    MatrixRow,
    QuizSpec,
    fill_blueprint,
    parse_quiz_spec,
)
from rag.generation.tasks.quiz.checks import (
    deterministic_flags,
    has_equivalent_numeric_options,
    has_trivial_negation_pair,
    is_valid_thpt_4char_numeric,
    text_external_reference_issue,
)
from rag.generation.tasks.quiz.exam_critic import evaluate_exam
from rag.generation.tasks.quiz.facts import _lexical as fact_lexical_gate
from rag.generation.tasks.quiz.items import LEVEL_TASK, _subject_quality_hint
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units
from rag.generation.tasks.quiz.visual_plan import (
    _check_math_readability,
    build_planned_visual_block,
)
from rag.visual import (
    VisualContractError,
    build_chem_structure_block,
    build_function_plot_block,
    build_variation_table_block,
    chem_facts,
    public_visual_block,
    validate_visual_block,
    verify_math_visual_claim,
)

from .quiz_baseline_fixtures import (
    FACT_GATE_CASES,
    LIVE_SUBJECT_RECORDS,
    NUMERIC_CASES,
    REFERENCE_LINT_CASES,
    WAVE2_QUALITY_CASES,
    WAVE3_VISUAL_CASES,
)


def _eval_numeric_cases() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    for case in NUMERIC_CASES:
        expr = case["expr"]
        expected = float(case["expected"])
        try:
            got: float | None = evaluate(normalize_latex_numeric(expr))
        except MathError:
            got = None
        math_ok = got is not None and math.isclose(got, expected, rel_tol=1e-9, abs_tol=1e-9)
        unsupported = unsupported_numbers(case["item_text"], case["support_text"])
        support_ok = (not unsupported) if case["should_support"] else bool(unsupported)
        if not (math_ok and support_ok):
            failures.append(
                {
                    "id": case["id"],
                    "math_ok": math_ok,
                    "got": got,
                    "expected": expected,
                    "support_ok": support_ok,
                    "unsupported": unsupported,
                }
            )
    total = len(NUMERIC_CASES)
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "failures": failures,
    }


def _eval_reference_lint_cases() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    for case in REFERENCE_LINT_CASES:
        got = text_external_reference_issue(
            case["text"],
            has_table=bool(case["has_table"]),
            has_figure=bool(case["has_figure"]),
        )
        if got != case["expect_issue"]:
            failures.append(
                {
                    "id": case["id"],
                    "expected": case["expect_issue"],
                    "got": got,
                }
            )
    total = len(REFERENCE_LINT_CASES)
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "failures": failures,
    }


def _eval_fact_visual_cases() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    for case in FACT_GATE_CASES:
        record: dict[str, Any] = {
            "source_id": "eval-src",
            "section_path": ["Chủ đề mẫu"],
            "text": case["quote"],
            "source_spans": [{"start": 0, "end": len(case["quote"]), "source_start": 0, "source_end": len(case["quote"])}],
        }
        if case["with_table"]:
            record["text"] = "| Kim loại | Khối lượng mol |\n|---|---|\n| Li | 7 |\n| Na | 23 |"
            case_quote = record["text"]
        else:
            case_quote = case["quote"]
        if case["with_figure"]:
            record["figures"] = [
                {
                    "document_id": "doc-eval-1",
                    "document_version_id": "ver-eval-1",
                    "block_id": "fig-eval-1",
                    "page": 1,
                    "caption": "Hình minh họa",
                    "description": "",
                }
            ]
        evidence = [{"id": "S1", "title": "Chủ đề mẫu", "text": record["text"], "record": record}]
        verdict = fact_lexical_gate(
            [
                {
                    "id": f"f-{case['id']}",
                    "ku_id": "ku-eval",
                    "statement": case["statement"],
                    "kind": "property",
                    "level_hint": "hieu",
                    "quotes": [{"source_id": "eval-src", "quote": case_quote, "start": 0, "end": len(case_quote), "evidence_id": "S1"}],
                }
            ],
            SimpleNamespace(evidence=evidence),
        )
        kept = bool(verdict.value)
        if kept != case["expect_kept"]:
            failures.append(
                {
                    "id": case["id"],
                    "expected_kept": case["expect_kept"],
                    "got_kept": kept,
                    "reasons": verdict.flags,
                }
            )
    total = len(FACT_GATE_CASES)
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "failures": failures,
    }


def _eval_synthetic_exam_audit() -> dict[str, Any]:
    spec = QuizSpec(
        class_id="eval-cls",
        purpose="ASSESSMENT",
        grade=10,
        subject="Toán",
        language="vi",
        scope=(),
        matrix=(
            MatrixRow(section="Toán 10", type="single_choice", level="biet", count=1, section_key="part_1"),
            MatrixRow(section="Hóa học 11", type="multiple_choice", level="hieu", count=1, section_key="part_1"),
            MatrixRow(section="Toán 10", type="true_false_4", level="hieu", count=1, section_key="part_2"),
            MatrixRow(
                section="Toán 10",
                type="short_answer",
                level="van_dung",
                count=2,
                section_key="part_3",
                answer_format="thpt_4char_numeric",
            ),
        ),
    )
    items = [
        (
            "s-1",
            "part_1",
            "biết",
            "biet",
            "Hàm số bậc hai có hệ số góc bằng 0,5.",
            None,
            {
                "type": "single_choice",
                "stem": "Biết hệ số góc bằng 0,5; giá trị đó viết dưới dạng phân số tối giản là bao nhiêu?",
                "correct_answer": r"$\frac{1}{2}$",
                "distractors": [{"text": r"$\frac{1}{3}$"}, {"text": "$2$"}, {"text": "$-2$"}],
                "explanation": "Độ dốc bằng 0,5 tức bằng 1/2.",
                "evidence": [{"quote": "Hàm số bậc hai có hệ số góc bằng 0,5.", "source_id": "src-1"}],
            },
            True,
        ),
        (
            "s-2",
            "part_1",
            "hiểu",
            "hieu",
            "Khi tăng áp suất, cân bằng tổng hợp NH3 chuyển dịch sang chiều tạo NH3 và làm giảm số mol khí.",
            None,
            {
                "type": "multiple_choice",
                "stem": "Những phát biểu nào đúng khi tăng áp suất hệ tổng hợp amoniac?",
                "correct_answers": ["Tăng hiệu suất tạo amoniac", "Chuyển dịch theo chiều giảm số mol khí"],
                "distractors": [{"text": "Không ảnh hưởng tới cân bằng"}, {"text": "Giảm tốc độ phản ứng thuận"}],
                "explanation": "Theo nguyên lí Le Chatelier.",
                "evidence": [{"quote": "Khi tăng áp suất, cân bằng tổng hợp NH3 chuyển dịch sang chiều tạo NH3 và làm giảm số mol khí.", "source_id": "src-2"}],
            },
            True,
        ),
        (
            "s-3",
            "part_2",
            "hiểu",
            "hieu",
            "Tứ giác có hai cặp cạnh đối song song là hình bình hành. Hai đường chéo cắt nhau tại trung điểm mỗi đường.",
            None,
            {
                "type": "true_false_4",
                "context": "Cho tứ giác ABCD có các cạnh đối song song như hình bình hành.",
                "statements": [
                    {"text": "ABCD là hình bình hành.", "truth": True, "evidence": [{"quote": "Tứ giác có hai cặp cạnh đối song song là hình bình hành."}]},
                    {"text": "Hai đường chéo cắt nhau tại trung điểm mỗi đường.", "truth": True, "evidence": [{"quote": "Hai đường chéo cắt nhau tại trung điểm mỗi đường."}]},
                    {"text": "Bốn cạnh luôn bằng nhau.", "truth": False},
                    {"text": "Tổng bốn góc trong bằng 180 độ.", "truth": False},
                ],
                "explanation": "Áp dụng tính chất hình bình hành.",
            },
            True,
        ),
        (
            "s-4",
            "part_3",
            "vận dụng",
            "van_dung",
            "Phương trình có nghiệm x = -2,5.",
            "thpt_4char_numeric",
            {
                "type": "short_answer",
                "stem": "Biết phương trình bậc nhất $2x + 5 = 0$, tìm nghiệm $x$.",
                "answer": {"kind": "number", "value": "-2,5", "unit": "", "tolerance": 0.0, "computation": "", "computation_verified": True},
                "explanation": "Tính được nghiệm bằng -2,5.",
            },
            True,
        ),
        (
            "s-5",
            "part_3",
            "vận dụng",
            "van_dung",
            "Giá trị lớn nhất của biểu thức bằng -12,34.",
            "thpt_4char_numeric",
            {
                "type": "short_answer",
                "stem": "Tìm giá trị lớn nhất của biểu thức bằng -12,34.",
                "answer": {"kind": "number", "value": "-12,34", "unit": "", "tolerance": 0.0, "computation": "", "computation_verified": True},
                "explanation": "Đáp án vượt 4 ký tự.",
            },
            False,
        ),
    ]

    drafts: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []
    layouts: list[dict[str, Any]] = []
    for slot_id, sec_key, _label, level, unit_text, answer_format, item, key_correct in items:
        flags = deterministic_flags(item, unit_text, answer_format=answer_format)
        ext_issue = text_external_reference_issue(
            str(item.get("stem") or item.get("context") or ""),
            has_table=False,
            has_figure=False,
        )
        if ext_issue:
            flags.append(ext_issue)
        status_gen = review.FLAGGED if flags else review.PASSED
        draft: dict[str, Any] = {
            "id": f"draft-{slot_id}",
            "slot_id": slot_id,
            "type": item["type"],
            "section_key": sec_key,
            "level": level,
            "status": status_gen,
            "status_at_generation": status_gen,
            "flags": flags,
            "fact_ids": [f"fact-{slot_id}"],
            "item": item,
        }
        if slot_id == "s-5":
            draft = review.review(draft, "reject", reviewer_id="eval-teacher", reason="language")
        else:
            draft = review.review(draft, "accept", reviewer_id="eval-teacher")
        drafts.append(draft)
        audits.append({"draft_id": draft["id"], "key_correct": key_correct})
        layouts.append(
            {
                "slot_id": slot_id,
                "type": item["type"],
                "section_key": sec_key,
                "points": 1.0,
                "answer_format": answer_format,
                **({"key": ["A"]} if item["type"] == "single_choice" else {}),
            }
        )

    critic = evaluate_exam(drafts, spec, layouts)
    report = quiz_report(drafts, audits)
    return {
        "quiz_report": report,
        "exam_critic": critic,
        "thpt_4char_checks": {
            "valid_-2,5": is_valid_thpt_4char_numeric("-2,5"),
            "invalid_-12,34": not is_valid_thpt_4char_numeric("-12,34"),
        },
    }


def _eval_wave2_quality_cases() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    for case in WAVE2_QUALITY_CASES:
        kind = case["kind"]
        if kind == "equiv_options":
            got = has_equivalent_numeric_options(case["options"])
            if got != case["expect"]:
                failures.append({"id": case["id"], "expected": case["expect"], "got": got})
        elif kind == "tf_negation":
            got = has_trivial_negation_pair(case["statements"])
            if got != case["expect"]:
                failures.append({"id": case["id"], "expected": case["expect"], "got": got})
        elif kind == "essay_copy":
            flags = deterministic_flags(case["item"], case["item"]["model_answer"])
            got = "essay_rubric_copies_model_answer" in flags
            if got != case["expect_flag"]:
                failures.append({"id": case["id"], "expected": case["expect_flag"], "got": got})
    prompt_checks_ok = (
        "without mechanical" in LEVEL_TASK["biet"]
        and "parroting" in LEVEL_TASK["hieu"]
        and "Toán" in _subject_quality_hint("Toán học")
        and r"\ce{" in _subject_quality_hint("Hóa học")
    )
    if not prompt_checks_ok:
        failures.append({"id": "prompt-quality-markers", "expected": True, "got": False})
    total = len(WAVE2_QUALITY_CASES) + 1
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "failures": failures,
    }


def _eval_wave3_visual_cases() -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    for case in WAVE3_VISUAL_CASES:
        try:
            if case["kind"] == "math":
                vt = build_variation_table_block(case["spec"], block_id=f"vt-{case['id']}")
                fp = build_function_plot_block(case["spec"], block_id=f"fp-{case['id']}")
                expr_str = case["spec"]["function"]["expr"]
                ok = (
                    verify_math_visual_claim(vt["computed"], expected_extrema_count=case["expect_extrema"])
                    and verify_math_visual_claim(fp["computed"], expected_asymptotes=case["expect_asymptotes"])
                    and expr_str not in vt["alt"]
                    and expr_str not in fp["alt"]
                    and "spec" not in (public_visual_block(fp, audience="student") or {})
                )
                if not ok:
                    failures.append({"id": case["id"], "reason": "math_invariant_failed"})
            elif case["kind"] == "chem":
                blk = build_chem_structure_block(case["spec"], block_id=f"chem-{case['id']}")
                pub = public_visual_block(blk, audience="student") or {}
                if (
                    blk["computed"]["formula"] != case["expect_formula"]
                    or "spec" in pub
                    or "engine" in pub
                    or pub.get("computed", {}).get("name")
                    or pub.get("computed", {}).get("formula")
                ):
                    failures.append({"id": case["id"], "reason": "chem_invariant_failed"})
            elif case["kind"] == "chem_layout":
                blk = build_chem_structure_block(case["spec"], block_id=f"chem-{case['id']}")
                coords = [(a["x"], a["y"]) for a in blk["computed"]["atoms"]]
                min_dist = min(
                    ((coords[i][0] - coords[j][0]) ** 2 + (coords[i][1] - coords[j][1]) ** 2) ** 0.5
                    for i in range(len(coords))
                    for j in range(i + 1, len(coords))
                )
                if blk["computed"]["formula"] != case["expect_formula"] or min_dist < case["min_dist"]:
                    failures.append({"id": case["id"], "reason": "chem_layout_overlap"})
            elif case["kind"] == "math_reject":
                rejected = False
                try:
                    build_variation_table_block(case["spec"], block_id=f"vt-{case['id']}")
                except ValueError:
                    rejected = True
                if not rejected:
                    failures.append({"id": case["id"], "reason": "math_dos_not_rejected"})
            elif case["kind"] == "chem_reject":
                rejected = False
                try:
                    build_chem_structure_block(case["spec"], block_id=f"chem-{case['id']}")
                except ValueError:
                    rejected = True
                if not rejected:
                    failures.append({"id": case["id"], "reason": "chem_bad_valence_not_rejected"})
            elif case["kind"] == "contract_unhashable":
                vt = build_variation_table_block(
                    {"function": {"class": "poly3", "expr": "x^3 - 3*x"}},
                    block_id=f"vt-{case['id']}",
                )
                bad = {**vt, "computed": {**vt["computed"], "d_marks": [[]]}}
                rejected = False
                try:
                    validate_visual_block(bad, require_spec=False)
                except VisualContractError:
                    rejected = True
                if not rejected or public_visual_block(bad) is not None:
                    failures.append({"id": case["id"], "reason": "unhashable_contract_not_safe"})
            elif case["kind"] == "chem_student_leak":
                blk = build_chem_structure_block(case["spec"], block_id=f"chem-{case['id']}")
                pub = public_visual_block(blk, audience="student") or {}
                alt_l = pub.get("alt", "").lower()
                if (
                    pub.get("computed", {}).get("name")
                    or pub.get("computed", {}).get("formula")
                    or "spec" in pub
                    or "engine" in pub
                    or any(term in alt_l for term in case["forbidden_terms"])
                ):
                    failures.append({"id": case["id"], "reason": "chem_student_payload_leaked"})
            elif case["kind"] == "chem_expanded":
                blk = build_chem_structure_block(case["spec"], block_id=f"chem-{case['id']}")
                comp = blk["computed"]
                coords = [(a["x"], a["y"]) for a in comp["atoms"]]
                min_dist = min(
                    ((coords[i][0] - coords[j][0]) ** 2 + (coords[i][1] - coords[j][1]) ** 2) ** 0.5
                    for i in range(len(coords))
                    for j in range(i + 1, len(coords))
                )
                if (
                    comp["formula"] != case["expect_formula"]
                    or len(comp["atoms"]) != case["expect_total_atoms"]
                    or len(comp["bonds"]) != case["expect_bonds"]
                    or any(a["h"] != 0 for a in comp["atoms"])
                    or min_dist < case["min_dist"]
                ):
                    failures.append({"id": case["id"], "reason": "chem_expanded_failed"})
            elif case["kind"] == "chem_facts_parity":
                blks = [
                    build_chem_structure_block({"dict_id": case["dict_id"], "style": st})
                    for st in ("condensed_2d", "skeletal", "expanded")
                ]
                fact_sets = [chem_facts(b) for b in blks]
                ring_smiles = chem_facts(build_chem_structure_block({"smiles": case["smiles_ring"]}))
                if (
                    not all(fs == fact_sets[0] for fs in fact_sets)
                    or fact_sets[0]["pi_bonds"] != case["expect_pi"]
                    or fact_sets[0]["ring_count"] != case["expect_rings"]
                    or fact_sets[0]["degree_of_unsaturation"] != case["expect_k"]
                    or ring_smiles["pi_bonds"] != case["expect_pi"]
                    or ring_smiles["ring_count"] != case["expect_rings"]
                ):
                    failures.append({"id": case["id"], "reason": "chem_facts_parity_failed"})
            elif case["kind"] == "visual_answer_check":
                lactic = build_chem_structure_block({"dict_id": "chem:lactic_acid"})
                vt = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}})
                checks_ok = (
                    visual_check.check_visual_answer(
                        {
                            "type": "single_choice",
                            "stem": "Phân tử khối của hợp chất sau bằng bao nhiêu?",
                            "correct_answer": "$60$",
                            "distractors": [{"text": "$90$"}, {"text": "$46$"}],
                            "blocks": [lactic],
                        }
                    )
                    == "visual_key_mismatch"
                    and visual_check.check_visual_answer(
                        {
                            "type": "single_choice",
                            "stem": "Số liên kết pi của chất sau là",
                            "correct_answer": "$1$",
                            "distractors": [{"text": "$2$"}, {"text": "$0$"}],
                            "blocks": [lactic],
                        }
                    )
                    is None
                    and visual_check.check_visual_answer(
                        {
                            "type": "single_choice",
                            "stem": "Số nghiệm của phương trình $f(x) = 2$ là",
                            "correct_answer": "$2$",
                            "distractors": [{"text": "$3$"}, {"text": "$1$"}],
                            "blocks": [vt],
                        }
                    )
                    == "visual_key_mismatch"
                    and visual_check.check_visual_answer(
                        {
                            "type": "single_choice",
                            "stem": "Giá trị lớn nhất của hàm số trên đoạn $[-2; 2]$ bằng",
                            "correct_answer": "$4$",
                            "distractors": [{"text": "$0$"}, {"text": "$2$"}],
                            "blocks": [vt],
                        }
                    )
                    is None
                    and visual_check.check_visual_answer(
                        {
                            "type": "single_choice",
                            "stem": "Khẳng định nào sau đây là SAI?",
                            "correct_answer": "Hàm số đạt cực đại tại $x = -1$.",
                            "distractors": [{"text": "Hàm số đồng biến trên $(1; +\\infty)$."}],
                            "blocks": [vt],
                        }
                    )
                    == "visual_key_mismatch"
                )
                if not checks_ok:
                    failures.append({"id": case["id"], "reason": "visual_answer_check_failed"})
            elif case["kind"] == "visual_two_phase_plan":
                sol_plot = build_planned_visual_block(
                    {
                        "kind": "function_plot",
                        "function_class": "poly3",
                        "expr": "x^3 - 3*x + 2",
                        "hide_guides": True,
                        "caption": "Minh họa lời giải",
                    },
                    placement="solution",
                )
                chem_exp = build_planned_visual_block(
                    {
                        "kind": "chem_structure",
                        "dict_id": "chem:lactic_acid",
                        "style": "expanded",
                        "caption": "",
                    },
                    placement="stem",
                )
                ugly_plot = build_planned_visual_block(
                    {
                        "kind": "function_plot",
                        "function_class": "poly3",
                        "expr": "x^3 - 5*x",
                        "caption": "",
                    },
                    placement="stem",
                )
                _check_math_readability(sol_plot)
                rejected_ugly = False
                try:
                    _check_math_readability(ugly_plot)
                except ContractError as err:
                    rejected_ugly = err.code == "visual_unreadable_values"
                sol_lines = visual_check.block_figure_lines(sol_plot)
                chem_lines = visual_check.block_figure_lines(chem_exp)
                if (
                    sol_plot["placement"] != "solution"
                    or sol_plot["spec"].get("view") != {"guides": False}
                    or chem_exp["spec"].get("style") != "expanded"
                    or not rejected_ugly
                    or not sol_lines
                    or not chem_lines
                ):
                    failures.append({"id": case["id"], "reason": "visual_two_phase_plan_failed"})
            elif case["kind"] == "visual_mode_blueprint":
                parsed_spec = parse_quiz_spec(
                    {
                        "class_id": "eval-vm",
                        "purpose": "ASSESSMENT_DRAFT",
                        "grade": 12,
                        "subject": "Toán học",
                        "language": "vi",
                        "scope": [{"document_version_id": "doc-eval", "section_paths": []}],
                        "matrix": [
                            {
                                "section": "Chương 1",
                                "type": "single_choice",
                                "level": "hieu",
                                "count": 1,
                                "visual_mode": "required",
                            },
                            {
                                "section": "Chương 1",
                                "type": "short_answer",
                                "level": "hieu",
                                "count": 1,
                                "visual_mode": "off",
                            },
                        ],
                    }
                )
                rejected_opt4 = False
                try:
                    parse_quiz_spec(
                        {
                            "class_id": "eval-vm",
                            "purpose": "PRACTICE",
                            "grade": 12,
                            "subject": "Toán học",
                            "scope": [{"document_version_id": "doc-eval", "section_paths": []}],
                            "matrix": [
                                {
                                    "section": "Chương 1",
                                    "type": "single_choice",
                                    "level": "biet",
                                    "count": 1,
                                    "visual_mode": "options_4",
                                }
                            ],
                        }
                    )
                except ValueError:
                    rejected_opt4 = True
                rec_plain = {
                    "id": "r-plain",
                    "source_id": "src-eval",
                    "document_version_id": "doc-eval",
                    "section_path": ["Chương 1", "Bài 1"],
                    "text": "Giới thiệu chung về quy ước ký hiệu tập hợp và phép toán logic cơ bản trong chương đầu.",
                }
                rec_vis = {
                    "id": "r-vis",
                    "source_id": "src-eval",
                    "document_version_id": "doc-eval",
                    "section_path": ["Chương 1", "Bài 2"],
                    "text": "Khảo sát hàm số bậc ba và vẽ bảng biến thiên xác định cực đại cực tiểu, khoảng đồng biến nghịch biến.",
                }
                kus = build_knowledge_units(
                    [rec_plain, rec_vis],
                    count_tokens=lambda t: max(1, len(t) // 4),
                    max_tokens=400,
                )
                facts_map = {
                    kus[0].id: [{"id": "f-plain", "statement": "Quy ước ký hiệu logic.", "kind": "definition", "level_hint": "hieu"}],
                    kus[1].id: [{"id": "f-vis", "statement": "Bảng biến thiên chỉ rõ cực trị và khoảng đồng biến của hàm số.", "kind": "property", "level_hint": "hieu"}],
                }
                plan = fill_blueprint(parsed_spec, kus, facts_map, seed=11)
                if (
                    not rejected_opt4
                    or [r.visual_mode for r in parsed_spec.matrix] != ["required", "off"]
                    or plan["slots"][0]["fact_ids"] != ["f-vis"]
                    or plan["slots"][0]["visual_mode"] != "required"
                    or plan["slots"][1]["visual_mode"] != "off"
                ):
                    failures.append({"id": case["id"], "reason": "visual_mode_blueprint_failed"})
        except ValueError as exc:
            failures.append({"id": case["id"], "reason": str(exc)})
    total = len(WAVE3_VISUAL_CASES)
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "failures": failures,
    }


def run_offline_eval() -> dict[str, Any]:
    numeric = _eval_numeric_cases()
    ref_lint = _eval_reference_lint_cases()
    fact_visual = _eval_fact_visual_cases()
    wave2_quality = _eval_wave2_quality_cases()
    wave3_visual = _eval_wave3_visual_cases()
    exam_audit = _eval_synthetic_exam_audit()
    all_passed = (
        numeric["passed"] == numeric["total"]
        and ref_lint["passed"] == ref_lint["total"]
        and fact_visual["passed"] == fact_visual["total"]
        and wave2_quality["passed"] == wave2_quality["total"]
        and wave3_visual["passed"] == wave3_visual["total"]
        and bool(exam_audit["quiz_report"]["release_gate_ok"])
        and all(exam_audit["thpt_4char_checks"].values())
    )
    total_gates = (
        numeric["total"]
        + ref_lint["total"]
        + fact_visual["total"]
        + wave2_quality["total"]
        + wave3_visual["total"]
    )
    passed_gates = (
        numeric["passed"]
        + ref_lint["passed"]
        + fact_visual["passed"]
        + wave2_quality["passed"]
        + wave3_visual["passed"]
    )
    return {
        "version": "quiz-eval-baseline-3",
        "mode": "offline",
        "overall_gate_pass_rate": round(passed_gates / total_gates, 4) if total_gates else 1.0,
        "all_gates_passed": all_passed,
        "numeric_gates": numeric,
        "reference_lint_gates": ref_lint,
        "fact_visual_gates": fact_visual,
        "wave2_quality_gates": wave2_quality,
        "wave3_visual_gates": wave3_visual,
        "synthetic_exam_audit": exam_audit,
    }


def run_live_eval(*, model: str, base_url: str) -> dict[str, Any]:
    """Optional end-to-end live quiz generation smoke benchmark via OpenAI-compatible API."""
    from rag.generation.openai_compatible import OpenAICompatibleGenerator
    from rag.generation.pipeline import GroundedTaskPipeline
    from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
    from rag.generation.tasks.quiz.job import run_job
    from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units
    from rag.retrieval.canonical_harness import LexicalTokenBudget

    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("Missing OPENAI_API_KEY or LLM_API_KEY for --live evaluation")

    budget = LexicalTokenBudget()
    units = build_knowledge_units(
        [
            {
                **rec,
                "source_spans": [
                    {
                        "start": 0,
                        "end": len(rec["text"]),
                        "source_start": 0,
                        "source_end": len(rec["text"]),
                        "page": rec.get("page", 1),
                    }
                ],
            }
            for rec in LIVE_SUBJECT_RECORDS
        ],
        count_tokens=budget.count,
        max_tokens=450,
    )
    spec = parse_quiz_spec(
        {
            "class_id": "eval-live",
            "purpose": "PRACTICE",
            "scope": [
                {"document_version_id": rec["document_version_id"], "section_paths": []}
                for rec in LIVE_SUBJECT_RECORDS
            ],
            "matrix": [
                {"section": "Hàm số bậc hai", "type": "single_choice", "level": "biet", "count": 1},
                {"section": "Dao động điều hòa", "type": "single_choice", "level": "hieu", "count": 1},
                {"section": "Cân bằng hóa học", "type": "true_false_4", "level": "hieu", "count": 1},
            ],
            "grade": 11,
            "subject": "Toán - Lý - Hóa",
        }
    )
    gen = OpenAICompatibleGenerator(model=model, api_key=api_key, base_url=base_url)
    pipeline = GroundedTaskPipeline(gen)
    result = run_job(pipeline, spec, units, job_id="eval-live-job")
    return {
        "model": model,
        "base_url": base_url,
        "drafts": len(result.get("drafts") or []),
        "shortages": len(result.get("shortages") or []),
        "exam_critic": result.get("exam_critic"),
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    num = report["numeric_gates"]
    ref = report["reference_lint_gates"]
    fac = report["fact_visual_gates"]
    w2 = report["wave2_quality_gates"]
    w3 = report["wave3_visual_gates"]
    aud = report["synthetic_exam_audit"]["quiz_report"]
    lines = [
        f"# Quiz Eval Baseline ({report['version']}, mode={report['mode']})",
        f"- Overall gate pass rate: **{report['overall_gate_pass_rate'] * 100:.1f}%** (all_gates_passed={report['all_gates_passed']})",
        f"- LaTeX numeric normalizer & support: **{num['passed']}/{num['total']}** ({num['pass_rate'] * 100:.1f}%)",
        f"- Dangling reference lint gates: **{ref['passed']}/{ref['total']}** ({ref['pass_rate'] * 100:.1f}%)",
        f"- Fact visual evidence gates: **{fac['passed']}/{fac['total']}** ({fac['pass_rate'] * 100:.1f}%)",
        f"- Wave 2 pedagogy & quality gates: **{w2['passed']}/{w2['total']}** ({w2['pass_rate'] * 100:.1f}%)",
        f"- Wave 3 Dual-Target Visual gates: **{w3['passed']}/{w3['total']}** ({w3['pass_rate'] * 100:.1f}%)",
        f"- Synthetic batch release_gate_ok: **{aud['release_gate_ok']}** (accepted_without_edit={aud['accepted_without_edit_rate']}, wrong_unflagged={aud['wrong_key_passed_unflagged']})",
    ]
    if "live_eval" in report:
        live = report["live_eval"]
        lines.append(
            f"- Live eval ({live['model']}): drafts={live['drafts']}, shortages={live['shortages']}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Quiz evaluation baseline harness")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    parser.add_argument("--live", action="store_true", help="Also run live LLM generation smoke eval")
    parser.add_argument("--model", default=os.getenv("LLM_MODEL", "gpt-4o-mini"))
    parser.add_argument("--base-url", default=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    parser.add_argument("--out", type=Path, default=None, help="Optional file path to write JSON report")
    args = parser.parse_args(argv)

    report = run_offline_eval()
    if args.live:
        report["mode"] = "offline+live"
        report["live_eval"] = run_live_eval(model=args.model, base_url=args.base_url)

    if args.out is not None:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_markdown_report(report))
    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
