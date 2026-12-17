"""Tests for expanded AST-only safe_math hidden verifier and computed basis rendering."""
from __future__ import annotations

import math

import pytest
from rag.generation.grounding.safe_math import MathError, evaluate
from rag.generation.tasks.qa.render import COMPUTED_LABEL, render_answer
from rag.generation.tasks.qa.step import _verified_step_value


def test_safe_math_extended_whitelist_and_bounds():
    assert evaluate("ln(e^2)") == pytest.approx(2.0)
    assert evaluate("gcd(12, 18)") == pytest.approx(6.0)
    assert evaluate("gcd(12,18)") == pytest.approx(6.0)
    assert evaluate("lcm(12, 18)") == pytest.approx(36.0)
    assert evaluate("min(3, 7) + max(3, 7)") == pytest.approx(10.0)
    assert evaluate("factorial(5)") == pytest.approx(120.0)
    assert evaluate("factorial(17)") == pytest.approx(float(math.factorial(17)))
    assert evaluate("pct_change(100, 125)") == pytest.approx(25.0)
    assert evaluate("pct_change(80, 60)") == pytest.approx(-25.0)
    # Existing round/decimal-comma behavior stays intact.
    assert evaluate("round(3,14159, 2)") == pytest.approx(3.14)

    for bad in (
        "factorial(-1)",
        "factorial(1.5)",
        "factorial(18)",
        "factorial(200)",
        "gcd(12)",
        "gcd(1.5, 2)",
        "pct_change(0, 50)",
        "__import__('os').system('echo pwned')",
    ):
        with pytest.raises(MathError):
            evaluate(bad)


def test_step_verifier_uses_ast_only_functions():
    # Step-by-step verifier reuses expanded AST-only functions cleanly.
    val, _tol = _verified_step_value("Đáp số bằng 120", "factorial(5)")
    assert val == pytest.approx(120.0)


def test_render_answer_computed_basis_keeps_empty_citations():
    rendered = render_answer(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Kết quả kiểm tra số học: 120.",
                    "basis": "computed",
                    "evidence": [{"source_id": "should-never-appear", "quote": "ignored", "source_spans": []}],
                }
            ],
            "missing_parts": [],
        },
        lambda sid, _spans: {"document_name": sid, "page": 1},
    )
    assert rendered["claims"][0]["basis"] == "computed"
    assert rendered["claims"][0]["label"] == COMPUTED_LABEL
    assert rendered["claims"][0]["citations"] == []
