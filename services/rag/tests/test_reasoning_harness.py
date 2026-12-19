"""Unit tests for Test-Time Compute STEM Reasoning Harness (sandbox + K-branch + independent verifier)."""
from __future__ import annotations

import json

from rag.reasoning.harness import solve_with_reasoning_harness
from rag.reasoning.sandbox import run_python_sandbox, validate_python_ast
from rag.reasoning.verifier import are_answers_equivalent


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


def test_symbolic_answer_equivalence() -> None:
    assert are_answers_equivalent("3*ln(2)", "log(8)")
    assert are_answers_equivalent("1/32 (≈ 0.03125)", "0.03125")
    assert are_answers_equivalent(r"\frac{3\sqrt{3}}{2}", "sqrt(27)/2")
    assert not are_answers_equivalent("1/8", "1/32")


def test_independent_verifier_rejects_wrong_branch_and_accepts_true_branch() -> None:
    """Branch A hallucinates 1/8 with lazy assert; Branch B finds 1/32; Independent Verifier catches 1/8 and accepts 1/32."""

    class FakeParallelGenerator:
        def generate(self, messages, schema, **kwargs):
            sys_txt = messages[0]["content"]
            usr_txt = messages[-1]["content"]
            # Independent Verifier call
            if "Trọng tài Kiểm chứng Độc lập" in sys_txt:
                if "1/8" in usr_txt:
                    return {
                        "text": json.dumps(
                            {
                                "hypotheses": ["f(0)=1/16", "int f^3/(f')^2 = 1/64"],
                                "verify_code": "assert False, 'f(1) != 1/64 and integral != 1/64'",
                            }
                        )
                    }
                return {
                    "text": json.dumps(
                        {
                            "hypotheses": ["f(0)=1/16", "f(1)=1/64", "int (x+1)^3 f' = -1/8"],
                            "verify_code": (
                                "x = sp.Symbol('x')\n"
                                "f = sp.Rational(1, 16) / (x + 1)**2\n"
                                "fp = sp.diff(f, x)\n"
                                "assert f.subs(x, 0) == sp.Rational(1, 16)\n"
                                "assert f.subs(x, 1) == sp.Rational(1, 64)\n"
                                "assert sp.integrate((x + 1)**3 * fp, (x, 0, 1)) == sp.Rational(-1, 8)\n"
                                "assert sp.integrate(f**3 / fp**2, (x, 0, 1)) == sp.Rational(1, 64)\n"
                                "print('VERIFIED_ANSWER:', sp.integrate(f, (x, 0, 1)))"
                            ),
                        }
                    )
                }
            # Branch 1 (structural): lazy wrong answer 1/8
            if "GÓC NHÌN 1" in usr_txt:
                return {
                    "text": json.dumps(
                        {
                            "analysis": "Đoán vội ra 1/8",
                            "python_code": "print('VERIFIED_ANSWER:', sp.Rational(1, 8))",
                            "strategy": "Đoán vội.",
                            "answer": "1/8",
                        }
                    )
                }
            # Branch 2 (inequality): true answer 1/32
            if "GÓC NHÌN 2" in usr_txt:
                return {
                    "text": json.dumps(
                        {
                            "analysis": "Dùng Cauchy-Schwarz cho hai tích phân, dấu bằng khi f(x)=1/(16(x+1)^2).",
                            "python_code": "x=sp.Symbol('x')\nf=1/(16*(x+1)**2)\nprint('VERIFIED_ANSWER:', sp.integrate(f,(x,0,1)))",
                            "strategy": "Áp dụng Cauchy-Schwarz cho tích phân, tìm dấu bằng f(x)=1/(16(x+1)^2).",
                            "answer": "1/32",
                        }
                    )
                }
            # Branch 3 (oracle): fails sandbox
            return {
                "text": json.dumps(
                    {
                        "analysis": "Thử oracle bị lỗi",
                        "python_code": "assert False",
                        "strategy": "Oracle",
                        "answer": "0",
                    }
                )
            }

    res = solve_with_reasoning_harness(
        "Cho f(0)=4f(1)=1/16 ... Tính tích phân f(x)dx",
        generator=FakeParallelGenerator(),
        parallel_branches=3,
        use_independent_verifier=True,
    )
    assert res is not None
    assert res.verified is True
    assert res.independent_verified is True
    assert are_answers_equivalent(res.answer, "1/32")
    assert res.winning_branch == "inequality_symmetry"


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
            assert "AssertionError" in messages[-1]["content"]
            return {
                "text": json.dumps(
                    {
                        "analysis": "g'(x) = g(x) - f(x) + 6 => S = ln|(2+6)/(-5+6)| = 3*ln(2).",
                        "python_code": "ans = sp.log(sp.Rational(2 + 6, -5 + 6))\nassert sp.simplify(ans - 3*sp.log(2)) == 0\nprint('VERIFIED_ANSWER:', sp.simplify(ans))",
                        "strategy": "Tính g'(x) theo f'''(x)=6 để đưa về ∫|g'(x)/(g(x)+6)|dx = ln|(y_CĐ+6)/(y_CT+6)|.",
                        "answer": "3*ln(2)",
                    }
                )
            }

    gen = FakeSelfCorrectingGenerator()
    res = solve_with_reasoning_harness(
        "Cho f(x) = x^3+ax^2+bx+c ...",
        generator=gen,
        max_attempts=2,
        parallel_branches=1,
        use_independent_verifier=False,
    )
    assert res is not None
    assert res.verified is True
    assert res.attempts == 2
    assert are_answers_equivalent(res.answer, "3*ln(2)")
    assert "ĐÃ KIỂM CHỨNG PYTHON/SYMPY" in res.format_internal_context()


def test_freeform_multi_turn_tir_backtracks_and_verifies() -> None:
    """Plain-text TIR generator fails step 1 assertion, reads STDERR, backtracks in step 2, and passes."""

    class FakeTirGenerator:
        def __init__(self) -> None:
            self.step = 0

        def generate_text(self, messages, **kwargs) -> str:
            self.step += 1
            if self.step == 1:
                return (
                    "Thử đoán nghiệm nhanh:\n"
                    "```python\n"
                    "assert 2 == 3, 'wrong guess'\n"
                    "print('VERIFIED_ANSWER:', 1)\n"
                    "```\n"
                )
            assert "AssertionError" in messages[-1]["content"]
            return (
                "Quay lui và tính đúng:\n"
                "```python\n"
                "x = sp.Symbol('x')\n"
                "ans = sp.integrate(sp.sin(x) - sp.cos(x), (x, 0, sp.pi/2))\n"
                "assert ans == 0\n"
                "print('VERIFIED_ANSWER:', ans)\n"
                "```\n"
                "STRATEGY: Hoàn thành bình phương dưới dấu tích phân để suy ra f(x) = sin x - cos x.\n"
                "FINAL_ANSWER: 0\n"
            )

    res = solve_with_reasoning_harness(
        "Tính tích phân f(x) ...",
        generator=FakeTirGenerator(),
        use_independent_verifier=False,
        parallel_branches=1,
    )
    assert res is not None
    assert res.verified is True
    assert res.winning_branch == "tir_structural"
    assert res.attempts == 2
    assert are_answers_equivalent(res.answer, "0")
    assert "Hoàn thành bình phương" in res.strategy

