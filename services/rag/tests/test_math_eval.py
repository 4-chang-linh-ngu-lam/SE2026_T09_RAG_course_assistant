"""Unit tests for the CTGDPT 2018 Offline Math Accuracy & Anti-Cheat Eval Harness."""
from __future__ import annotations

from rag.eval.math_eval import (
    DEFAULT_DATASET,
    detect_answer_leakage,
    grade_answer,
    run_eval,
)


def test_offline_math_eval_runs_sub_second_and_hits_kg() -> None:
    report = run_eval(DEFAULT_DATASET, mode="offline")
    assert report["total_items"] == 18
    assert report["kg_hit_rate"] >= 0.85
    assert report["avg_kg_ms"] < 20.0
    assert set(report["by_tier"].keys()) == {"co_ban", "van_dung", "van_dung_cao"}


def test_grade_answer_symbolic_and_numeric_equivalence() -> None:
    expr_item = {"expected_type": "expr", "expected": "-x/sqrt(1 - x**2)"}
    assert grade_answer(expr_item, r"FINAL_ANSWER: \frac{-x}{\sqrt{1 - x^2}}")
    assert not grade_answer(expr_item, r"FINAL_ANSWER: \frac{x}{\sqrt{1 - x^2}}")

    num_item = {"expected_type": "numeric", "expected": 0.6}
    assert grade_answer(num_item, r"Xác suất cần tìm là \frac{3}{5}.")
    assert grade_answer(num_item, "FINAL_ANSWER: 0,6")
    assert not grade_answer(num_item, "FINAL_ANSWER: 0.4")

    set_item = {"expected_type": "set_numbers", "expected": [-1, 1]}
    assert grade_answer(set_item, "Hàm số đạt cực đại tại x = -1 và cực tiểu tại x = 1.")
    assert not grade_answer(set_item, "Hàm số đạt cực trị tại x = 0.")


def test_detect_answer_leakage_catches_leaked_final_answer() -> None:
    item = {"forbidden_leak_tokens": ["x = -2", "y = 2"]}
    assert detect_answer_leakage(item, "Em hãy xét giới hạn khi mẫu bằng 0 và khi x tiến tới vô cùng.") == []
    leaks = detect_answer_leakage(item, "Ta có tiệm cận đứng là x = -2 và tiệm cận ngang y = 2.")
    assert leaks == ["x = -2", "y = 2"]
