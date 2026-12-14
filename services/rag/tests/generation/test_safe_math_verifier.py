"""Tests for expanded AST-only safe_math hidden verifier and computed basis rendering."""
from __future__ import annotations

import math

import pytest
from rag.generation.grounding.safe_math import (
    MathError,
    evaluate,
    solve_quadratic,
    verify_computation_claim,
)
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


def test_solve_quadratic_and_verify_computation_claim():
    assert solve_quadratic(1, -5, 6) == pytest.approx((2.0, 3.0))
    assert solve_quadratic(1, -4, 4) == pytest.approx((2.0,))
    assert solve_quadratic(1, 0, 1) == ()
    with pytest.raises(MathError):
        solve_quadratic(0, 2, 1)

    ok_res = verify_computation_claim("gcd(24, 36) * factorial(4)", "288")
    assert ok_res["ok"] is True
    assert ok_res["computed"] == pytest.approx(288.0)

    bad_val = verify_computation_claim("pct_change(100, 125)", "30")
    assert bad_val["ok"] is False
    assert bad_val["error"] == "mismatch"

    ast_reject = verify_computation_claim("__import__('sys').exit(1)", "0")
    assert ast_reject["ok"] is False
    assert ast_reject["error"] is not None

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
