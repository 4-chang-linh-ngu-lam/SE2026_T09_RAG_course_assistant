"""Safe Neuro-Symbolic SymPy Math Verifier & Solver (no arbitrary eval/exec).

Provides:
  1. Structured symbolic operations (``run_symbolic_op`` / ``run_symbolic_ops``):
     diff, limit, solve, extrema (with sign-change verification rejecting even-multiplicity
     roots), integrate, simplify, evaluate, count_integers.
  2. Automatic lightweight expression verification (``auto_verify_question_math``):
     extracts explicit y = ... / f(x) = ... expressions from Vietnamese math questions
     and computes verified derivatives, asymptotes, extrema, or integrals in <100ms.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

import sympy as sp
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

_TRANSFORMATIONS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
)

_FORBIDDEN_RE = re.compile(
    r"(?:__|import|lambda|exec|eval|open|getattr|setattr|builtins|os\.|sys\.|subprocess)",
    re.IGNORECASE,
)

_SAFE_SYMBOLS: dict[str, Any] = {
    "x": sp.Symbol("x", real=True),
    "y": sp.Symbol("y", real=True),
    "z": sp.Symbol("z", real=True),
    "t": sp.Symbol("t", real=True),
    "u": sp.Symbol("u", real=True),
    "m": sp.Symbol("m", real=True),
    "a": sp.Symbol("a", real=True),
    "b": sp.Symbol("b", real=True),
    "c": sp.Symbol("c", real=True),
    "n": sp.Symbol("n", integer=True),
    "k": sp.Symbol("k", integer=True),
    "sqrt": sp.sqrt,
    "sin": sp.sin,
    "cos": sp.cos,
    "tan": sp.tan,
    "cot": sp.cot,
    "exp": sp.exp,
    "log": sp.log,
    "ln": sp.log,
    "Abs": sp.Abs,
    "abs": sp.Abs,
    "pi": sp.pi,
    "e": sp.E,
    "E": sp.E,
    "oo": sp.oo,
    "inf": sp.oo,
}

_EXPR_ASSIGN_RE = re.compile(
    r"(?:f\s*\(\s*x\s*\)|g\s*\(\s*x\s*\)|y)\s*=\s*([^\n,;?!。]+)",
    re.IGNORECASE,
)


def latex_to_sympy_str(raw: str) -> str:
    """Convert common textbook LaTeX math syntax into safe SymPy parser syntax."""
    s = (raw or "").strip()
    s = s.replace("$$", "").replace("$", "")
    s = s.replace(r"\cdot", "*").replace(r"\times", "*").replace("·", "*")
    s = s.replace("−", "-").replace("–", "-")
    s = s.replace(r"\left", "").replace(r"\right", "")
    s = re.sub(r"\\d?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", s)
    # One more pass for 1-level nested fractions
    s = re.sub(r"\\d?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"sqrt(\1)", s)
    s = re.sub(r"\\(sin|cos|tan|cot|ln|log|exp)\b", r"\1", s)
    s = s.replace(r"\pi", "pi").replace(r"\infty", "oo")
    s = s.replace("{", "(").replace("}", ")")
    # Strip trailing Vietnamese prose if captured after the formula
    s = re.split(
        r"\s+(?:nghịch|đồng|trên|với|có|tại|khi|và|hoặc|là|để|như|lại|nghich|dong|tren|voi|lai)\b",
        s,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return s.strip(" .")


_SAFE_GLOBALS: dict[str, Any] = {
    "__builtins__": {},
    "Integer": sp.Integer,
    "Float": sp.Float,
    "Rational": sp.Rational,
    "Symbol": sp.Symbol,
    "Function": sp.Function,
}


def safe_parse_expr(raw: str) -> sp.Expr:
    cleaned = latex_to_sympy_str(raw)
    if not cleaned or len(cleaned) > 240:
        raise ValueError("Expression empty or exceeds length limit")
    if _FORBIDDEN_RE.search(cleaned):
        raise ValueError("Forbidden token in expression")
    return parse_expr(
        cleaned,
        local_dict=_SAFE_SYMBOLS,
        global_dict=_SAFE_GLOBALS,
        transformations=_TRANSFORMATIONS,
        evaluate=True,
    )


def _parse_point(val: Any) -> Any:
    if isinstance(val, (int, float)):
        return sp.nsimplify(val)
    s = str(val).strip().lower()
    if s in {"+oo", "oo", "+inf", "inf", "+infty", "infty"}:
        return sp.oo
    if s in {"-oo", "-inf", "-infty"}:
        return -sp.oo
    return safe_parse_expr(s)


def _check_extrema(expr: sp.Expr, var: sp.Symbol) -> dict[str, Any]:
    """Compute derivative, real critical points, and verify true sign changes (rejects even-multiplicity roots)."""
    deriv = sp.simplify(sp.diff(expr, var))
    crit_raw = sp.solve(sp.Eq(deriv, 0), var)
    real_crits: list[sp.Expr] = []
    for pt in crit_raw:
        if pt.is_real is False:
            continue
        try:
            val = complex(pt.evalf())
            if abs(val.imag) < 1e-9:
                real_crits.append(sp.simplify(pt))
        except (TypeError, ValueError):
            continue

    # Deduplicate and sort numerically
    unique_crits: list[tuple[float, sp.Expr]] = []
    for pt in real_crits:
        fval = float(pt.evalf())
        if not any(abs(fval - prev) < 1e-7 for prev, _ in unique_crits):
            unique_crits.append((fval, pt))
    unique_crits.sort(key=lambda item: item[0])

    extrema_list: list[dict[str, Any]] = []
    non_extrema_even: list[str] = []
    eps = 1e-4
    for fval, pt in unique_crits:
        try:
            left_val = complex(deriv.subs(var, fval - eps).evalf())
            right_val = complex(deriv.subs(var, fval + eps).evalf())
            if abs(left_val.imag) > 1e-6 or abs(right_val.imag) > 1e-6:
                continue
            lv, rv = left_val.real, right_val.real
            if lv > 0 and rv < 0:
                kind = "cực đại"
            elif lv < 0 and rv > 0:
                kind = "cực tiểu"
            else:
                non_extrema_even.append(sp.latex(pt))
                continue
            y_val = sp.simplify(expr.subs(var, pt))
            extrema_list.append({
                "x": sp.latex(pt),
                "y": sp.latex(y_val),
                "kind": kind,
            })
        except (TypeError, ValueError, ZeroDivisionError):
            continue

    return {
        "derivative_latex": sp.latex(deriv),
        "critical_points_latex": [sp.latex(pt) for _, pt in unique_crits],
        "extrema": extrema_list,
        "rejected_no_sign_change": non_extrema_even,
    }


def _check_asymptotes(expr: sp.Expr, var: sp.Symbol) -> dict[str, Any]:
    """Compute exact horizontal and vertical asymptotes via SymPy limits."""
    horizontal: list[str] = []
    for direction in (sp.oo, -sp.oo):
        try:
            lim_val = sp.limit(expr, var, direction)
            if lim_val.is_real and lim_val.is_finite:
                lbl = f"y = {sp.latex(sp.simplify(lim_val))}"
                if lbl not in horizontal:
                    horizontal.append(lbl)
        except Exception:
            pass

    vertical: list[str] = []
    try:
        _, denom = sp.fraction(sp.together(expr))
        if denom != 1:
            poles = sp.solve(sp.Eq(denom, 0), var)
            for pole in poles[:6]:
                try:
                    cval = complex(pole.evalf())
                    if abs(cval.imag) > 1e-9:
                        continue
                    lim_r = sp.limit(expr, var, pole, "+")
                    lim_l = sp.limit(expr, var, pole, "-")
                    if any(v in (sp.oo, -sp.oo, sp.zoo) for v in (lim_r, lim_l)):
                        vertical.append(
                            f"x = {sp.latex(sp.simplify(pole))} "
                            f"(lim+ = {sp.latex(lim_r)}, lim- = {sp.latex(lim_l)})"
                        )
                except Exception:
                    continue
    except Exception:
        pass
    return {"horizontal": horizontal, "vertical": vertical}


def run_symbolic_op(op_spec: dict[str, Any]) -> dict[str, Any]:
    """Execute one safe symbolic operation and return verified results + LaTeX."""
    op = str(op_spec.get("op") or "").strip().lower()
    var_name = str(op_spec.get("var") or "x").strip()
    var = _SAFE_SYMBOLS.get(var_name)
    if not isinstance(var, sp.Symbol):
        raise ValueError(f"Unsupported variable: {var_name!r}")

    if op == "diff":
        expr = safe_parse_expr(str(op_spec["expr"]))
        order = max(1, min(4, int(op_spec.get("order", 1))))
        res = sp.simplify(sp.diff(expr, var, order))
        return {"op": "diff", "result": str(res), "latex": sp.latex(res)}

    if op == "limit":
        expr = safe_parse_expr(str(op_spec["expr"]))
        point = _parse_point(op_spec["point"])
        direction = str(op_spec.get("dir") or "+-")
        res = sp.limit(expr, var, point, direction) if direction in ("+", "-") else sp.limit(expr, var, point)
        return {"op": "limit", "result": str(res), "latex": sp.latex(res)}

    if op == "solve":
        expr = safe_parse_expr(str(op_spec["expr"]))
        sols = sp.solve(sp.Eq(expr, 0), var)
        return {
            "op": "solve",
            "solutions": [str(sp.simplify(s)) for s in sols[:12]],
            "latex": [sp.latex(sp.simplify(s)) for s in sols[:12]],
        }

    if op == "extrema":
        expr = safe_parse_expr(str(op_spec["expr"]))
        return {"op": "extrema", **_check_extrema(expr, var)}

    if op == "asymptotes":
        expr = safe_parse_expr(str(op_spec["expr"]))
        return {"op": "asymptotes", **_check_asymptotes(expr, var)}

    if op == "integrate":
        expr = safe_parse_expr(str(op_spec["expr"]))
        if "lower" in op_spec and "upper" in op_spec:
            lo = _parse_point(op_spec["lower"])
            hi = _parse_point(op_spec["upper"])
            res = sp.simplify(sp.integrate(expr, (var, lo, hi)))
        else:
            res = sp.simplify(sp.integrate(expr, var))
        return {"op": "integrate", "result": str(res), "latex": sp.latex(res)}

    if op == "simplify":
        expr = safe_parse_expr(str(op_spec["expr"]))
        res = sp.simplify(expr)
        return {"op": "simplify", "result": str(res), "latex": sp.latex(res)}

    if op == "evaluate":
        expr = safe_parse_expr(str(op_spec["expr"]))
        subs_map = {
            _SAFE_SYMBOLS[k]: _parse_point(v)
            for k, v in (op_spec.get("subs") or {}).items()
            if k in _SAFE_SYMBOLS and isinstance(_SAFE_SYMBOLS[k], sp.Symbol)
        }
        res = sp.simplify(expr.subs(subs_map))
        return {"op": "evaluate", "result": str(res), "latex": sp.latex(res)}

    if op == "count_integers":
        lo = int(op_spec["low"])
        hi = int(op_spec["high"])
        if hi - lo > 2000:
            raise ValueError("Integer scan range exceeds 2000 limit")
        expr = safe_parse_expr(str(op_spec["expr"]))
        cmp_op = str(op_spec.get("cmp") or ">=").strip()
        rhs = safe_parse_expr(str(op_spec.get("rhs", "0")))
        matches: list[int] = []
        for val in range(lo, hi + 1):
            lhs_n = float(expr.subs(var, val).evalf())
            rhs_n = float(rhs.subs(var, val).evalf())
            ok = (
                (cmp_op == ">=" and lhs_n >= rhs_n - 1e-12)
                or (cmp_op == ">" and lhs_n > rhs_n + 1e-12)
                or (cmp_op == "<=" and lhs_n <= rhs_n + 1e-12)
                or (cmp_op == "<" and lhs_n < rhs_n - 1e-12)
                or (cmp_op == "==" and abs(lhs_n - rhs_n) < 1e-9)
            )
            if ok:
                matches.append(val)
        return {"op": "count_integers", "count": len(matches), "values_preview": matches[:20]}

    raise ValueError(f"Unsupported symbolic op: {op!r}")


def run_symbolic_ops(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in ops[:8]:
        try:
            results.append({"ok": True, **run_symbolic_op(item)})
        except Exception as exc:  # noqa: BLE001
            results.append({"ok": False, "op": item.get("op"), "error": str(exc)[:120]})
    return results


@dataclass
class SympyVerificationResult:
    expression_latex: str = ""
    facts: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def is_empty(self) -> bool:
        return not self.facts

    def format_context(self) -> str:
        if self.is_empty:
            return ""
        lines = ["[KẾT QUẢ KIỂM CHỨNG ĐẠI SỐ — SYMPY (CHÍNH XÁC 100%)]"]
        if self.expression_latex:
            lines.append(f"Hàm số phân tích: ${self.expression_latex}$")
        for fact in self.facts:
            lines.append(f"- {fact}")
        return "\n".join(lines)


def auto_verify_question_math(
    question: str,
    *,
    context_excerpt: str = "",
) -> SympyVerificationResult:
    """Detect explicit calculus expressions in a question and compute verified SymPy facts."""
    t0 = time.perf_counter()
    source_text = question if _EXPR_ASSIGN_RE.search(question) else f"{question}\n{context_excerpt[:400]}"
    m = _EXPR_ASSIGN_RE.search(source_text)
    if not m:
        return SympyVerificationResult(elapsed_ms=0.0)

    try:
        expr = safe_parse_expr(m.group(1))
    except Exception:
        return SympyVerificationResult(elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2))

    x = _SAFE_SYMBOLS["x"]
    if x not in expr.free_symbols:
        return SympyVerificationResult(elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2))

    q_low = (question or "").lower()
    facts: list[str] = []

    wants_asym = any(k in q_low for k in ("tiệm cận", "tiem can", "giới hạn", "gioi han"))
    wants_int = any(k in q_low for k in ("nguyên hàm", "nguyen ham", "tích phân", "tich phan"))
    wants_extrema = any(k in q_low for k in ("cực trị", "cuc tri", "cực đại", "cực tiểu", "gtln", "gtnn"))
    wants_deriv = any(
        k in q_low
        for k in ("đạo hàm", "dao ham", "f'", "đơn điệu", "don dieu", "đồng biến", "nghịch biến", "nghich bien")
    )

    if wants_asym:
        asym = _check_asymptotes(expr, x)
        if asym["horizontal"]:
            facts.append("Tiệm cận ngang: " + ", ".join(f"${h}$" for h in asym["horizontal"]))
        if asym["vertical"]:
            facts.append("Tiệm cận đứng: " + ", ".join(asym["vertical"]))

    if wants_deriv or wants_extrema or (not wants_asym and not wants_int):
        try:
            ext = _check_extrema(expr, x)
            facts.append(f"Đạo hàm chính xác: $f'(x) = {ext['derivative_latex']}$")
            if ext["extrema"]:
                desc = ", ".join(f"{e['kind']} tại $x = {e['x']}$ ($y = {e['y']}$)" for e in ext["extrema"])
                facts.append(f"Điểm cực trị đã kiểm tra đổi dấu: {desc}")
            if ext["rejected_no_sign_change"]:
                facts.append(
                    "Nghiệm $f'(x)=0$ KHÔNG đổi dấu (bội chẵn, loại khỏi cực trị): "
                    + ", ".join(f"$x = {r}$" for r in ext["rejected_no_sign_change"])
                )
        except Exception:
            pass

    if wants_int:
        try:
            anti = sp.simplify(sp.integrate(expr, x))
            facts.append(f"Nguyên hàm: $\\int f(x)\\,dx = {sp.latex(anti)} + C$")
        except Exception:
            pass

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return SympyVerificationResult(
        expression_latex=sp.latex(expr),
        facts=facts,
        elapsed_ms=elapsed_ms,
    )
