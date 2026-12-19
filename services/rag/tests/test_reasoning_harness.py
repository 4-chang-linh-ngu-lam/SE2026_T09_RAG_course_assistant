"""Unit tests for the general-purpose STEM Reasoning Harness (sandbox + self-correction)."""
from __future__ import annotations

import json

from rag.reasoning.harness import solve_with_reasoning_harness
from rag.reasoning.sandbox import run_python_sandbox, validate_python_ast


def test_sandbox_blocks_unsafe_imports_and_dunders() -> None:
    assert validate_python_ast("import os\nos.system('whoami')")
    assert validate_python_ast("open('/etc/passwd').read()")
    assert validate_python_ast("().__class__.__base__.__subclasses__()")
    assert validate_python_ast("eval('1+1')")
    res = run_python_sandbox("import subprocess\nprint(1)")
    assert not res.ok
    assert "Blocked by sandbox policy" in res.stderr


def test_sandbox_executes_sympy_and_catches_failed_assertion() -> None:
    good = run_python_sandbox(
        "x = sp.Symbol('x')\n"
        "f = x**3 - 3*x\n"
        "crit = sp.solve(sp.diff(f, x), x)\n"
        "assert set(crit) == {-1, 1}\n"
        "print('VERIFIED_ANSWER:', sp.integrate(x**2, (x, 0, 3)))\n"
    )
    assert good.ok, good.stderr
    assert "VERIFIED_ANSWER: 9" in good.stdout

    bad = run_python_sandbox("assert 2 + 2 == 5\nprint('VERIFIED_ANSWER: 5')")
    assert not bad.ok
    assert "AssertionError" in bad.stderr


def test_sandbox_enforces_timeout() -> None:
    res = run_python_sandbox("while True:\n    pass", timeout_s=0.6)
    assert not res.ok
    assert "TimeoutError" in res.stderr


def test_harness_self_corrects_after_failed_assertion() -> None:
    class FakeSelfCorrectingGenerator:
        def __init__(self) -> None:
            self.calls = 0

        def generate(self, messages, schema, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "text": json.dumps(
                        {
                            "analysis": "Thử đoán đại g(x) = x^3 + 6.",
                            "python_code": "x = sp.Symbol('x')\ng = x**3 + 6\ncrit = sp.solve(sp.diff(g, x), x)\nassert len(crit) == 2\nprint('VERIFIED_ANSWER: 27/4')",
                            "strategy": "Thử đoán.",
                            "answer": "27/4",
                        }
                    )
                }
            # Second turn receives AssertionError feedback and self-corrects
            assert "AssertionError" in messages[-1]["content"]
            return {
                "text": json.dumps(
                    {
                        "analysis": "g'(x) = g(x) - f(x) + 6 => (f(x)/(g(x)+6) - 1) = -g'(x)/(g(x)+6) => S = ln|(2+6)/(-5+6)| = ln(8) = 3*ln(2).",
                        "python_code": "ans = sp.log(sp.Rational(2 + 6, -5 + 6))\nassert sp.simplify(ans - 3*sp.log(2)) == 0\nprint('VERIFIED_ANSWER:', sp.simplify(ans))",
                        "strategy": "Tính g'(x) theo f'''(x)=6 để đưa tích phân về dạng ∫|g'(x)/(g(x)+6)|dx = ln|(y_CĐ+6)/(y_CT+6)|.",
                        "answer": "3*ln(2)",
                    }
                )
            }

    gen = FakeSelfCorrectingGenerator()
    res = solve_with_reasoning_harness("Cho f(x) = x^3+ax^2+bx+c ...", generator=gen, max_attempts=2)
    assert res is not None
    assert res.verified is True
    assert res.attempts == 2
    assert "3*log(2)" in res.answer or "log(8)" in res.answer
    assert "ĐÃ KIỂM CHỨNG PYTHON/SYMPY" in res.format_internal_context()
