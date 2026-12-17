"""Unit tests for Wave 2 Quiz pedagogy prompts, quality checks, critic, and Tutor expand fail-soft."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rag.eval.quiz_eval_harness import run_offline_eval
from rag.generation.pipeline import TaskResult
from rag.generation.tasks.qa.expand import expand_query
from rag.generation.tasks.quiz import facts as quiz_facts
from rag.generation.tasks.quiz import items as quiz_items
from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
from rag.generation.tasks.quiz.checks import (
    deterministic_flags,
    has_equivalent_numeric_options,
    has_trivial_negation_pair,
)
from rag.generation.tasks.quiz.exam_critic import evaluate_exam
from rag.generation.tasks.quiz.verify import checks_verifier


@pytest.mark.unit
def test_expand_query_fails_soft_when_pipeline_omits_queries():
    fake_pipeline = SimpleNamespace(
        run=lambda spec, _task_in, _ev, **_kw: TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={"status": "answered", "claims": []},
        )
    )
    out = expand_query(fake_pipeline, "Liên kết cộng hóa trị là gì?")
    assert out["queries"] == []
    assert "provenance" in out


@pytest.mark.unit
def test_equivalent_numeric_options_catches_latex_equivalents_and_spares_units_or_variables():
    assert has_equivalent_numeric_options([r"$\frac{1}{2}$", "0,5", "$2$", "$-1$"]) is True
    assert has_equivalent_numeric_options(["12 km/h", "12,0 km/h", "24 km/h", "6 km/h"]) is True
    assert has_equivalent_numeric_options([r"$15\%$", "0,15", "$0,3$", "$1$"]) is True
    assert has_equivalent_numeric_options([r"$2\sqrt{3}$", r"$\sqrt{12}$", "$4$", "$6$"]) is True

    # Must NEVER false-positive on differing units, algebra expressions, or symbolic quantities.
    assert has_equivalent_numeric_options(["60 km/h", "60 m/s", "30 km/h", "10 m/s"]) is False
    assert has_equivalent_numeric_options(["60 km/h", "60", "30 km/h", "15 km/h"]) is False
    assert has_equivalent_numeric_options(["$2x + 1$", "$2x - 1$", "$2S$", "$2$"]) is False
    assert has_equivalent_numeric_options(["$12$ bạn", "$12$ điểm", "$24$", "$6$"]) is False


@pytest.mark.unit
def test_checks_verifier_rejects_equivalent_numeric_options_for_retry():
    bad_item = {
        "type": "single_choice",
        "stem": "Giá trị của $\\frac{1}{4} + \\frac{1}{4}$ là bao nhiêu?",
        "correct_answer": r"$\frac{1}{2}$",
        "distractors": [
            {"text": "0,5", "misconception": "Biểu diễn số thập phân trùng đáp án"},
            {"text": "2", "misconception": "Cộng sai mẫu số"},
            {"text": "1", "misconception": "Cộng tử giữ mẫu 2"},
        ],
        "explanation": "Tổng bằng 0,5.",
        "computation": "1/4 + 1/4",
        "computation_verified": True,
        "evidence": [{"quote": "Giá trị bằng 0,5."}],
    }
    ctx = SimpleNamespace(evidence=[{"text": "Giá trị bằng 0,5."}], task_input={})
    verdict = checks_verifier(bad_item, ctx)
    assert verdict.reject == "equivalent_numeric_options"
    assert "equivalent_numeric_options" in verdict.flags


@pytest.mark.unit
def test_trivial_negation_pair_and_essay_copy_flags():
    trivial_stmts = [
        {"text": "Động lượng của hệ kín luôn được bảo toàn.", "truth": True},
        {"text": "Động lượng của hệ kín không luôn được bảo toàn.", "truth": False},
        {"text": "Xung lượng lực bằng độ biến thiên động lượng.", "truth": True},
        {"text": "Động lượng là đại lượng vô hướng dương.", "truth": False},
    ]
    assert has_trivial_negation_pair(trivial_stmts) is True

    valid_stmts = [
        {"text": "Vận tốc bằng quãng đường chia thời gian.", "truth": True},
        {"text": "Xe đi 120 km trong 2 giờ có vận tốc 60 km/h.", "truth": True},
        {"text": "Vận tốc bằng quãng đường nhân thời gian.", "truth": False},
        {"text": "Xe đi 120 km trong 2 giờ có vận tốc 40 km/h.", "truth": False},
    ]
    assert has_trivial_negation_pair(valid_stmts) is False

    tf_item = {"type": "true_false_4", "context": "Xét chuyển động cơ.", "statements": trivial_stmts}
    assert "true_false_trivial_negation_pair" in deterministic_flags(tf_item, "")

    essay_dup = {
        "type": "short_essay",
        "stem": "Trình bày định luật bảo toàn khối lượng.",
        "rubric": "Tổng khối lượng các chất sản phẩm bằng tổng khối lượng các chất tham gia.",
        "model_answer": "Tổng khối lượng các chất sản phẩm bằng tổng khối lượng các chất tham gia.",
    }
    assert "essay_rubric_copies_model_answer" in deterministic_flags(essay_dup, essay_dup["model_answer"])

    essay_good = {
        **essay_dup,
        "rubric": "- Nêu được định luật.\n- Viết được hệ thức bảo toàn khối lượng.",
    }
    assert "essay_rubric_copies_model_answer" not in deterministic_flags(essay_good, essay_good["model_answer"])


@pytest.mark.unit
def test_pedagogy_prompts_preserve_versions_and_inject_subject_quality_hints():
    assert quiz_facts.VERSION == "quiz-fact-extract-1"
    assert quiz_facts.VERSION_V2 == "quiz-fact-extract-2"
    assert quiz_items.ITEM_VERSION == "quiz-item-4"
    assert quiz_items.ITEM_VERSION_V2 == "quiz-item-5"
    assert "without mechanical" in quiz_items.LEVEL_TASK["biet"]
    assert "parroting" in quiz_items.LEVEL_TASK["hieu"]
    assert "Thpt" not in quiz_items._TYPE_SYSTEM_V2["true_false_4"]  # exact casing below
    assert "2025 national exam Part II" in quiz_items._TYPE_SYSTEM_V2["true_false_4"]
    assert "LEVEL_HINT" not in quiz_facts._SYSTEM  # lowercase prompt text
    assert "level_hint carefully" in quiz_facts._SYSTEM

    ev_text = (
        "Phản ứng thuận nghịch đạt cân bằng hóa học khi tốc độ phản ứng thuận bằng tốc độ phản ứng nghịch. "
        "Khi tăng áp suất, cân bằng chuyển dịch theo chiều làm giảm số mol khí."
    )
    evidence = [
        {
            "id": "S1",
            "title": "Hóa 11 > Cân bằng",
            "text": ev_text,
            "record": {
                "source_id": "s1",
                "section_path": ["Hóa 11"],
                "text": ev_text,
                "source_spans": [{"start": 0, "end": len(ev_text), "source_start": 0, "source_end": len(ev_text)}],
            },
        }
    ]
    task_input = {
        "type": "true_false_4",
        "level": "hieu",
        "grade": 11,
        "subject": "Hóa học",
        "language": "vi",
        "facts": [{"statement": "Tốc độ thuận bằng nghịch khi cân bằng.", "kind": "definition"}],
    }
    msgs = quiz_items.build_messages_v2(task_input, evidence)
    assert r"$\ce{...}$" in msgs[0]["content"]
    assert "SUBJECT QUALITY (Hóa học)" in msgs[0]["content"]
    assert "SUBJECT QUALITY (Toán)" in quiz_items._subject_quality_hint("Toán")
    assert "SUBJECT QUALITY (Vật lí)" in quiz_items._subject_quality_hint("Vật lý")
    assert "SUBJECT QUALITY (Sinh học)" in quiz_items._subject_quality_hint("Sinh học")


@pytest.mark.unit
def test_exam_critic_reports_requested_by_level_and_trivial_tf_warnings():
    spec = parse_quiz_spec(
        {
            "class_id": "c1",
            "purpose": "PRACTICE",
            "grade": 11,
            "subject": "Vật lí",
            "scope": [{"document_version_id": "v1", "section_paths": []}],
            "options": {"parallel_forms": 2},
            "matrix": [
                {"section": "Bài 1", "type": "single_choice", "level": "biet", "count": 2},
                {"section": "Bài 1", "type": "true_false_4", "level": "hieu", "count": 1},
            ],
        }
    )
    drafts = [
        {
            "id": "d1",
            "slot_id": "r1-0",
            "type": "true_false_4",
            "section_key": "part_2",
            "level": "hieu",
            "status": "FLAGGED",
            "flags": ["true_false_trivial_negation_pair"],
            "fact_ids": ["f1"],
            "item": {
                "type": "true_false_4",
                "context": "Động lượng.",
                "statements": [
                    {"text": "Động lượng được bảo toàn.", "truth": True},
                    {"text": "Động lượng không được bảo toàn.", "truth": False},
                    {"text": "A", "truth": True},
                    {"text": "B", "truth": False},
                ],
            },
        }
    ]
    report = evaluate_exam(drafts, spec, [{"slot_id": "r1-0", "type": "true_false_4"}])
    assert report["requested_by_level"] == {"biet": 4, "hieu": 2, "van_dung": 0}
    assert report["trivial_tf_slots"] == ["r1-0"]
    assert "trivial_true_false_pairs" in report["warnings"]
    assert run_offline_eval()["wave2_quality_gates"]["pass_rate"] == 1.0
