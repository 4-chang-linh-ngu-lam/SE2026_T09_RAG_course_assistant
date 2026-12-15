"""Deterministic SymPy-backed math compute engine for Dual-Target Visual Blocks v1.

Parses ONLY narrow ASCII math expressions via Python ``ast.parse`` before
constructing SymPy expressions (never ``sympy.sympify`` on untrusted text).
"""

from __future__ import annotations

import ast
import math
import re
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

import sympy as sp

from .contract import (
    MAX_EXPR_CHARS,
    MAX_PLOT_SEGMENTS,
    MAX_PLOT_TICKS,
    MAX_PLOT_TOTAL_POINTS,
    VARIATION_FUNCTION_NAMES,
    VARIATION_ROWS,
    VISUAL_ENGINE_NAME,
    VISUAL_ENGINE_VERSION,
    VISUAL_SCHEMA_VERSION,
    VisualContractError,
    compute_spec_hash,
    normalize_plot_view,
    validate_visual_block,
)
from .table_engine import build_manual_variation_table_block

_ASCII_EXPR_RE = re.compile(r"^[0-9x+\-*/^().\s]{1,120}$")
_X = sp.Symbol("x", real=True)
_MAX_AST_NODES = 48
_MAX_LITERAL_COEFF = 20.0
_MAX_DEGREE = 4
_MAX_AST_NUM_DEGREE = 6
_MAX_AST_DEN_DEGREE = 2


def _eval_ast_to_sympy(node: ast.AST, *, state: dict[str, int]) -> tuple[sp.Expr, int, int]:
    """Evaluate a restricted univariate AST node and track (expr, num_deg, den_deg) bounds."""
    state["nodes"] += 1
    if state["nodes"] > _MAX_AST_NODES:
        raise VisualContractError("math_expr_ast_too_large")
    if isinstance(node, ast.Expression):
        return _eval_ast_to_sympy(node.body, state=state)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise VisualContractError("math_expr_invalid_constant")
        fval = float(node.value)
        if not math.isfinite(fval) or abs(fval) > _MAX_LITERAL_COEFF:
            raise VisualContractError("math_expr_coeff_out_of_range")
        if isinstance(node.value, int):
            return sp.Integer(node.value), 0, 0
        return sp.Rational(str(node.value)), 0, 0
    if isinstance(node, ast.Name):
        if node.id != "x":
            raise VisualContractError(f"math_expr_forbidden_symbol:{node.id}")
        return _X, 1, 0
    if isinstance(node, ast.UnaryOp):
        operand, nd, dd = _eval_ast_to_sympy(node.operand, state=state)
        if isinstance(node.op, ast.UAdd):
            return operand, nd, dd
        if isinstance(node.op, ast.USub):
            return -operand, nd, dd
        raise VisualContractError("math_expr_forbidden_unary")
    if isinstance(node, ast.BinOp):
        left, l_nd, l_dd = _eval_ast_to_sympy(node.left, state=state)
        if isinstance(node.op, ast.Pow):
            if not (
                isinstance(node.right, ast.Constant)
                and isinstance(node.right.value, int)
                and not isinstance(node.right.value, bool)
            ):
                raise VisualContractError("math_expr_pow_exponent_must_be_int")
            exp_val = int(node.right.value)
            if not 0 <= exp_val <= _MAX_DEGREE:
                raise VisualContractError("math_expr_pow_out_of_range")
            new_nd = l_nd * exp_val
            new_dd = l_dd * exp_val
            if new_nd > _MAX_AST_NUM_DEGREE or new_dd > _MAX_AST_DEN_DEGREE:
                raise VisualContractError("math_expr_degree_exceeded")
            return left**exp_val, new_nd, new_dd
        right, r_nd, r_dd = _eval_ast_to_sympy(node.right, state=state)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            new_nd = max(l_nd + r_dd, r_nd + l_dd)
            new_dd = l_dd + r_dd
            if new_nd > _MAX_AST_NUM_DEGREE or new_dd > _MAX_AST_DEN_DEGREE:
                raise VisualContractError("math_expr_degree_exceeded")
            return (left + right if isinstance(node.op, ast.Add) else left - right), new_nd, new_dd
        if isinstance(node.op, ast.Mult):
            new_nd = l_nd + r_nd
            new_dd = l_dd + r_dd
            if new_nd > _MAX_AST_NUM_DEGREE or new_dd > _MAX_AST_DEN_DEGREE:
                raise VisualContractError("math_expr_degree_exceeded")
            return left * right, new_nd, new_dd
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise VisualContractError("math_expr_div_zero")
            new_nd = l_nd + r_dd
            new_dd = l_dd + r_nd
            if new_nd > _MAX_AST_NUM_DEGREE or new_dd > _MAX_AST_DEN_DEGREE:
                raise VisualContractError("math_expr_degree_exceeded")
            return left / right, new_nd, new_dd
    raise VisualContractError("math_expr_unsupported_ast")


def parse_safe_math_expr(expr_str: str) -> sp.Expr:
    """Strictly parse a bounded ASCII univariate ``x`` expression via Python AST."""
    if not isinstance(expr_str, str):
        raise VisualContractError("math_expr_not_str")
    raw = expr_str.strip()
    if not raw or len(raw) > MAX_EXPR_CHARS or not _ASCII_EXPR_RE.fullmatch(raw):
        raise VisualContractError("math_expr_invalid_chars")
    try:
        tree = ast.parse(raw.replace("^", "**"), mode="eval")
    except SyntaxError as exc:
        raise VisualContractError("math_expr_syntax") from exc
    expr, _, _ = _eval_ast_to_sympy(tree, state={"nodes": 0})
    return sp.together(expr)


def _validate_function_class(expr: sp.Expr, fclass: str) -> tuple[sp.Expr, list[sp.Expr]]:
    if expr.free_symbols - {_X}:
        raise VisualContractError("math_expr_unexpected_symbol")
    num, den = sp.fraction(sp.together(expr))
    num = sp.expand(num)
    den = sp.expand(den)
    if den == 0:
        raise VisualContractError("math_expr_zero_denominator")

    p_den = sp.Poly(den, _X)
    p_num = sp.Poly(num, _X)
    if fclass == "poly3":
        if p_den.degree() != 0 or p_num.degree() != 3:
            raise VisualContractError("invalid_poly3")
    elif fclass == "poly4_even":
        if p_den.degree() != 0 or p_num.degree() != 4:
            raise VisualContractError("invalid_poly4_even")
        if p_num.coeff_monomial(_X**3) != 0 or p_num.coeff_monomial(_X) != 0:
            raise VisualContractError("invalid_poly4_even_odd_terms")
    elif fclass == "rat_11":
        if p_den.degree() != 1 or p_num.degree() > 1:
            raise VisualContractError("invalid_rat_11")
        _, rem = sp.div(num, den, _X)
        if rem == 0:
            raise VisualContractError("degenerate_rat_11")
    elif fclass == "rat_21":
        if p_den.degree() != 1 or p_num.degree() != 2:
            raise VisualContractError("invalid_rat_21")
        _, rem = sp.div(num, den, _X)
        if rem == 0:
            raise VisualContractError("degenerate_rat_21")
    else:
        raise VisualContractError(f"unsupported_function_class:{fclass}")

    poles: list[sp.Expr] = []
    if p_den.degree() >= 1:
        poles = sorted(sp.solve(p_den.as_expr(), _X), key=lambda v: float(v.evalf()))
    return sp.together(num / den), poles


def _sympy_to_safe_tex(val: sp.Expr) -> tuple[str, str]:
    """Format an exact SymPy real number/infinity as safe closed-grammar TeX + exact key."""
    if val is sp.oo:
        return r"+\infty", "+inf"
    if val is -sp.oo:
        return r"-\infty", "-inf"
    simplified = sp.simplify(val)
    if simplified.is_Rational:
        p, q = int(simplified.p), int(simplified.q)
        if q == 1:
            return str(p), str(p)
        if p < 0:
            return rf"-\frac{{{abs(p)}}}{{{q}}}", f"{p}/{q}"
        return rf"\frac{{{p}}}{{{q}}}", f"{p}/{q}"

    fval = float(simplified.evalf())
    if not math.isfinite(fval):
        raise VisualContractError("non_finite_critical_value")
    exact_str = f"{fval:.4f}".rstrip("0").rstrip(".") or "0"
    if exact_str == "-0":
        exact_str = "0"
    raw_tex = sp.latex(simplified)
    cleaned_tex = (
        raw_tex.replace(r"\left", "")
        .replace(r"\right", "")
        .replace(r" ", "")
    )
    if (
        len(cleaned_tex) <= 48
        and "," not in cleaned_tex
        and "/" not in cleaned_tex
        and "$" not in cleaned_tex
        and "RootOf" not in cleaned_tex
    ):
        return cleaned_tex, exact_str
    return exact_str, exact_str


def _real_roots_of_poly(poly: sp.Poly) -> list[sp.Expr]:
    if poly.degree() <= 0:
        return []
    candidates: list[sp.Expr] = []
    if poly.degree() <= 3:
        try:
            for r in sp.solve(poly.as_expr(), _X):
                if r.is_real is False:
                    continue
                if sp.im(r.evalf()) != 0 and abs(float(sp.im(r.evalf()))) > 1e-9:
                    continue
                candidates.append(sp.re(r) if r.has(sp.I) else r)
        except (NotImplementedError, ValueError, TypeError, ArithmeticError):
            candidates = []
    if not candidates:
        candidates = list(sp.real_roots(poly))
    candidates.sort(key=lambda r: float(r.evalf()))
    unique: list[sp.Expr] = []
    for r in candidates:
        rf = float(r.evalf())
        if not any(abs(rf - float(prev.evalf())) < 1e-8 for prev in unique):
            unique.append(r)
    return unique


def _compute_variation_table(expr: sp.Expr, poles: list[sp.Expr]) -> dict[str, Any]:
    deriv = sp.together(sp.diff(expr, _X))
    d_num, _ = sp.fraction(deriv)
    crit_points = _real_roots_of_poly(sp.Poly(sp.expand(d_num), _X))

    pole_vals = [float(p.evalf()) for p in poles]
    milestones: list[tuple[sp.Expr, bool, bool]] = []
    for p in poles:
        milestones.append((p, True, False))
    for c in crit_points:
        cf = float(c.evalf())
        if any(abs(cf - pf) < 1e-8 for pf in pole_vals):
            continue
        milestones.append((c, False, True))
    milestones.sort(key=lambda item: float(item[0].evalf()))
    if len(milestones) > 7:
        milestones = milestones[:7]

    num_pts = [float(item[0].evalf()) for item in milestones]
    sample_xs: list[float] = []
    if not num_pts:
        sample_xs = [0.0]
    else:
        sample_xs.append(num_pts[0] - 1.0)
        for a, b in pairwise(num_pts):
            sample_xs.append(0.5 * (a + b))
        sample_xs.append(num_pts[-1] + 1.0)

    signs: list[str] = []
    arrows: list[str] = []
    for sx in sample_xs:
        probe = sp.Rational(str(round(sx, 6)))
        dval = float(deriv.subs(_X, probe).evalf())
        sgn = "+" if dval >= 0 else "-"
        signs.append(sgn)
        arrows.append("up" if sgn == "+" else "down")

    xs_out: list[dict[str, str]] = [{"tex": r"-\infty", "exact": "-inf"}]
    d_marks: list[str] = [""]
    ys_out: list[dict[str, Any]] = []

    lim_left = sp.limit(expr, _X, -sp.oo)
    left_tex, _ = _sympy_to_safe_tex(lim_left)
    ys_out.append(
        {
            "kind": "inf" if lim_left in (sp.oo, -sp.oo) else "value",
            "v": left_tex,
            "pos": "bottom" if arrows[0] == "up" else "top",
        }
    )

    for idx, (pt, is_pole, is_zero) in enumerate(milestones):
        pt_tex, pt_exact = _sympy_to_safe_tex(pt)
        xs_out.append({"tex": pt_tex, "exact": pt_exact})
        arr_l = arrows[idx]
        arr_r = arrows[idx + 1]
        if is_pole:
            d_marks.append("d")
            lim_l = sp.limit(expr, _X, pt, "-")
            lim_r = sp.limit(expr, _X, pt, "+")
            l_tex, _ = _sympy_to_safe_tex(lim_l)
            r_tex, _ = _sympy_to_safe_tex(lim_r)
            ys_out.append(
                {
                    "kind": "jump",
                    "left": {"v": l_tex, "pos": "top" if arr_l == "up" else "bottom"},
                    "right": {"v": r_tex, "pos": "bottom" if arr_r == "up" else "top"},
                }
            )
        else:
            d_marks.append("0" if is_zero else "")
            val = sp.simplify(expr.subs(_X, pt))
            val_tex, _ = _sympy_to_safe_tex(val)
            if arr_l == "up" and arr_r == "down":
                pos = "top"
            elif arr_l == "down" and arr_r == "up":
                pos = "bottom"
            else:
                pos = "mid"
            ys_out.append({"kind": "value", "v": val_tex, "pos": pos})

    xs_out.append({"tex": r"+\infty", "exact": "+inf"})
    d_marks.append("")
    lim_right = sp.limit(expr, _X, sp.oo)
    right_tex, _ = _sympy_to_safe_tex(lim_right)
    ys_out.append(
        {
            "kind": "inf" if lim_right in (sp.oo, -sp.oo) else "value",
            "v": right_tex,
            "pos": "top" if arrows[-1] == "up" else "bottom",
        }
    )

    return {
        "xs": xs_out,
        "d_marks": d_marks,
        "signs": signs,
        "arrows": arrows,
        "ys": ys_out,
    }


def _compute_asymptotes(expr: sp.Expr, fclass: str, poles: list[sp.Expr]) -> list[dict[str, Any]]:
    asymptotes: list[dict[str, Any]] = []
    for p in poles:
        asymptotes.append({"type": "v", "x": round(float(p.evalf()), 4)})
    if fclass == "rat_11":
        y_h = float(sp.limit(expr, _X, sp.oo).evalf())
        if math.isfinite(y_h):
            asymptotes.append({"type": "h", "y": round(y_h, 4)})
    elif fclass == "rat_21":
        num, den = sp.fraction(sp.together(expr))
        q, _ = sp.div(sp.expand(num), sp.expand(den), _X)
        pq = sp.Poly(q, _X)
        slope = float(pq.coeff_monomial(_X).evalf())
        intercept = float(pq.coeff_monomial(1).evalf())
        asymptotes.append(
            {
                "type": "oblique",
                "slope": round(slope, 4),
                "intercept": round(intercept, 4),
            }
        )
    return asymptotes


_AUTO_X_LIMIT = 25.0
_AUTO_Y_LIMIT = 400.0
_MAX_AXIS_TICKS = 12


def _nice_step(span: float) -> float:
    """Smallest 1/2/5 x 10^k step that keeps an axis at or under ``_MAX_AXIS_TICKS`` ticks."""
    magnitude = 1.0
    while True:
        for base in (1.0, 2.0, 5.0):
            step = base * magnitude
            if span / step + 1 <= _MAX_AXIS_TICKS:
                return step
        magnitude *= 10.0


def _auto_axis(anchors: list[float], *, floor_span: float, margin: float, limit: float) -> tuple[float, float]:
    """Window covering every anchor (and the origin's neighbourhood) snapped to the tick step.

    The window is never clamped below an anchor: a cubic with an extremum at y = 34 gets a
    window that reaches past 34 instead of cutting the extremum off at a fixed bound.
    """
    lo = min([-floor_span, *anchors])
    hi = max([floor_span, *anchors])
    pad = max(margin, 0.15 * (hi - lo))
    lo, hi = max(-limit, lo - pad), min(limit, hi + pad)
    step = _nice_step(hi - lo)
    return float(math.floor(lo / step) * step), float(math.ceil(hi / step) * step)


def _key_points(expr: sp.Expr, poles: list[sp.Expr]) -> list[dict[str, Any]]:
    """Extrema (with projection guides) and the y-intercept of the curve."""
    deriv = sp.together(sp.diff(expr, _X))
    d_num, _ = sp.fraction(deriv)
    crit_points = _real_roots_of_poly(sp.Poly(sp.expand(d_num), _X))
    pole_nums = [float(p.evalf()) for p in poles]
    points: list[dict[str, Any]] = []
    for c in crit_points:
        cf = float(c.evalf())
        if any(abs(cf - pf) < 1e-7 for pf in pole_nums):
            continue
        yf = float(expr.subs(_X, c).evalf())
        if math.isfinite(yf):
            points.append({"x": round(cf, 4), "y": round(yf, 4), "label": "", "guides": True})
    if not any(abs(pf) < 1e-7 for pf in pole_nums):
        y0_val = float(expr.subs(_X, 0).evalf())
        if math.isfinite(y0_val) and not any(abs(pt["x"]) < 1e-5 for pt in points):
            points.append({"x": 0.0, "y": round(y0_val, 4), "label": "", "guides": False})
    return points


def _auto_window(
    points: list[dict[str, Any]], poles: list[sp.Expr], asymptotes: list[dict[str, Any]]
) -> dict[str, float]:
    anchor_xs = [float(p.evalf()) for p in poles] + [pt["x"] for pt in points]
    anchor_ys = [pt["y"] for pt in points]
    for a in asymptotes:
        if a["type"] == "h":
            anchor_ys.append(a["y"])
        elif a["type"] == "oblique":
            anchor_ys.append(a["intercept"])
    x0, x1 = _auto_axis(anchor_xs, floor_span=3.0, margin=1.5, limit=_AUTO_X_LIMIT)
    y0, y1 = _auto_axis(anchor_ys, floor_span=3.0, margin=1.5, limit=_AUTO_Y_LIMIT)
    return {"x0": x0, "x1": x1, "y0": y0, "y1": y1}


def _clip_segment_y(
    x_a: float, y_a: float, x_b: float, y_b: float, y0: float, y1: float
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    if (y_a < y0 and y_b < y0) or (y_a > y1 and y_b > y1):
        return None
    if abs(y_b - y_a) < 1e-12:
        if y0 <= y_a <= y1:
            return (x_a, y_a), (x_b, y_b)
        return None

    def _interp_x(target_y: float) -> float:
        t = (target_y - y_a) / (y_b - y_a)
        return x_a + t * (x_b - x_a)

    p1x, p1y = x_a, y_a
    p2x, p2y = x_b, y_b
    for pt_is_first, px, py in ((True, p1x, p1y), (False, p2x, p2y)):
        if py < y0:
            nx, ny = _interp_x(y0), y0
        elif py > y1:
            nx, ny = _interp_x(y1), y1
        else:
            continue
        if pt_is_first:
            p1x, p1y = nx, ny
        else:
            p2x, p2y = nx, ny
    return (p1x, p1y), (p2x, p2y)


def _sample_segments(
    expr: sp.Expr, window: dict[str, float], poles: list[sp.Expr]
) -> list[list[list[float]]]:
    x0, x1, y0, y1 = window["x0"], window["x1"], window["y0"], window["y1"]
    pole_nums = sorted(float(p.evalf()) for p in poles if x0 < float(p.evalf()) < x1)
    gap = 0.02
    intervals: list[tuple[float, float]] = []
    cur = x0
    for p in pole_nums:
        if p - gap > cur + 0.05:
            intervals.append((cur, p - gap))
        cur = p + gap
    if x1 > cur + 0.05:
        intervals.append((cur, x1))

    fn = sp.lambdify(_X, expr, modules=["math"])
    raw_segments: list[list[list[float]]] = []
    per_interval_steps = max(40, min(140, MAX_PLOT_TOTAL_POINTS // max(len(intervals), 1) - 10))

    for a, b in intervals:
        samples: list[tuple[float, float]] = []
        for idx in range(per_interval_steps + 1):
            xv = a + (b - a) * (idx / per_interval_steps)
            try:
                yv = float(fn(xv))
            except (ZeroDivisionError, ValueError, OverflowError):
                continue
            if math.isfinite(yv):
                samples.append((xv, yv))
        current: list[list[float]] = []
        for (x_a, y_a), (x_b, y_b) in pairwise(samples):
            clipped = _clip_segment_y(x_a, y_a, x_b, y_b, y0, y1)
            if clipped is None:
                if len(current) >= 2:
                    raw_segments.append(current)
                current = []
                continue
            (cx1, cy1), (cx2, cy2) = clipped
            p_start = [round(cx1, 4), round(cy1, 4)]
            p_end = [round(cx2, 4), round(cy2, 4)]
            if not current:
                current.append(p_start)
            elif current[-1] != p_start:
                if abs(current[-1][0] - p_start[0]) < 1e-3 and abs(current[-1][1] - p_start[1]) < 1e-3:
                    pass
                else:
                    if len(current) >= 2:
                        raw_segments.append(current)
                    current = [p_start]
            if p_end != current[-1]:
                current.append(p_end)
        if len(current) >= 2:
            raw_segments.append(current)

    if len(raw_segments) > MAX_PLOT_SEGMENTS:
        raw_segments.sort(key=len, reverse=True)
        raw_segments = raw_segments[:MAX_PLOT_SEGMENTS]

    # Respect total point budget cleanly by thinning dense segments uniformly.
    total_pts = sum(len(seg) for seg in raw_segments)
    if total_pts > MAX_PLOT_TOTAL_POINTS and raw_segments:
        ratio = (MAX_PLOT_TOTAL_POINTS - 2 * len(raw_segments)) / max(total_pts, 1)
        thinned: list[list[list[float]]] = []
        for seg in raw_segments:
            keep = max(2, int(len(seg) * ratio))
            if keep >= len(seg):
                thinned.append(seg)
            else:
                step = (len(seg) - 1) / (keep - 1)
                idxs = sorted({0, len(seg) - 1, *(round(i * step) for i in range(keep))})
                thinned.append([seg[i] for i in idxs])
        raw_segments = thinned
    return raw_segments


def _nice_ticks(low: float, high: float, marks: Sequence[float] = ()) -> list[float]:
    """Regular 1/2/5-step ticks plus the readable (integer or half) coordinates in ``marks``.

    A guide that ends on a labelled tick lets the student read an extremum such as y = -16 on
    an axis whose step is 5; a regular tick too close to such a mark is dropped so the two
    labels do not overlap.
    """
    step = _nice_step(high - low)
    first = math.ceil(low / step - 1e-9)
    regular = []
    k = first
    while k * step <= high + 1e-9:
        regular.append(round(k * step, 4))
        k += 1
    extra: list[float] = []
    for m in marks:
        if low <= m <= high and abs(m * 2 - round(m * 2)) < 1e-6 and abs(m) > 1e-9:
            mark = round(m, 4)
            if not any(abs(mark - e) < 1e-6 for e in extra) and not any(abs(mark - r) < 1e-6 for r in regular):
                extra.append(mark)
    extra = extra[: max(0, MAX_PLOT_TICKS - _MAX_AXIS_TICKS)]
    kept = [r for r in regular if not any(abs(r - e) < 0.6 * step for e in extra)]
    return sorted(float(v) for v in kept + extra)


def build_variation_table_block(
    spec: dict[str, Any],
    *,
    block_id: str = "blk_var_1",
    caption: str = "",
    origin: str = "ai_spec",
    placement: str = "stem",
    alt: str = "",
) -> dict[str, Any]:
    """Compute a validated ``variation_table`` visual block from math ``spec``.

    ``spec.manual`` (a declared table of an abstract f) goes to ``table_engine``; a function
    spec may ask for the derivative's sign table only (``rows: ["sign"]``) and name the
    function ``y`` (default), ``f`` or ``g``.
    """
    if isinstance(spec, dict) and "manual" in spec:
        if "function" in spec:
            raise VisualContractError("variation_spec_function_and_manual")
        return build_manual_variation_table_block(
            spec, block_id=block_id, caption=caption, origin=origin, placement=placement, alt=alt
        )
    fn_spec = spec.get("function") if isinstance(spec, dict) else None
    if not isinstance(fn_spec, dict):
        raise VisualContractError("invalid_math_spec")
    rows = tuple(spec.get("rows") or VARIATION_ROWS[0])
    if rows not in VARIATION_ROWS:
        raise VisualContractError("invalid_variation_rows")
    fn = spec.get("fn", "y")
    if fn not in VARIATION_FUNCTION_NAMES:
        raise VisualContractError("invalid_variation_fn")
    fclass = str(fn_spec.get("class") or "")
    parsed = parse_safe_math_expr(str(fn_spec.get("expr") or ""))
    expr, poles = _validate_function_class(parsed, fclass)
    computed = _compute_variation_table(expr, poles)
    if fn != "y":
        computed["fn"] = fn
    if rows == ("sign",):
        computed["ys"] = []
        computed["rows"] = ["sign"]
    # Defaults stay out of the spec, so a table built before rows/fn existed hashes the same.
    clean_spec: dict[str, Any] = {"function": {"class": fclass, "expr": str(fn_spec["expr"]).strip()}}
    if rows != VARIATION_ROWS[0]:
        clean_spec["rows"] = list(rows)
    if fn != "y":
        clean_spec["fn"] = fn
    default_alt = (
        "Bảng xét dấu của đạo hàm." if rows == ("sign",) else "Bảng biến thiên của hàm số trên tập xác định."
    )
    safe_alt = alt.strip() if alt.strip() else default_alt
    block = {
        "id": block_id,
        "kind": "variation_table",
        "schema_version": VISUAL_SCHEMA_VERSION,
        "origin": origin,
        "placement": placement,
        "spec": clean_spec,
        "computed": computed,
        "engine": {"name": VISUAL_ENGINE_NAME, "version": VISUAL_ENGINE_VERSION},
        "spec_hash": compute_spec_hash("variation_table", clean_spec),
        "caption": caption,
        "alt": safe_alt,
    }
    return validate_visual_block(block, require_spec=True)


def build_function_plot_block(
    spec: dict[str, Any],
    *,
    block_id: str = "blk_plot_1",
    caption: str = "",
    origin: str = "ai_spec",
    placement: str = "stem",
    alt: str = "",
) -> dict[str, Any]:
    """Compute a validated ``function_plot`` visual block from math ``spec``."""
    fn_spec = spec.get("function") if isinstance(spec, dict) else None
    if not isinstance(fn_spec, dict):
        raise VisualContractError("invalid_math_spec")
    fclass = str(fn_spec.get("class") or "")
    parsed = parse_safe_math_expr(str(fn_spec.get("expr") or ""))
    expr, poles = _validate_function_class(parsed, fclass)
    view = normalize_plot_view(spec.get("view", "auto"))
    options = view if isinstance(view, dict) else {}
    asymptotes = _compute_asymptotes(expr, fclass, poles)
    points = _key_points(expr, poles)
    window = options.get("window") or _auto_window(points, poles, asymptotes)
    if options.get("asymptotes") is False:
        asymptotes = []
    if options.get("key_points") is False:
        points = []
    elif options.get("guides") is False:
        points = [{**pt, "guides": False} for pt in points]
    points = [
        pt for pt in points
        if window["x0"] <= pt["x"] <= window["x1"] and window["y0"] <= pt["y"] <= window["y1"]
    ][:10]
    segments = _sample_segments(expr, window, poles)
    guided = [pt for pt in points if pt["guides"]]
    computed = {
        "window": window,
        "segments": segments,
        "asymptotes": asymptotes,
        "points": points,
        "ticks": {
            "x": _nice_ticks(window["x0"], window["x1"], [pt["x"] for pt in guided]),
            "y": _nice_ticks(window["y0"], window["y1"], [pt["y"] for pt in guided]),
        },
        "axis_labels": {"x": "x", "y": "y", "origin": "O"},
    }
    clean_spec = {
        "function": {"class": fclass, "expr": str(fn_spec["expr"]).strip()},
        "view": view,
    }
    safe_alt = alt.strip() if alt.strip() else "Đồ thị của hàm số trong mặt phẳng tọa độ Oxy."
    block = {
        "id": block_id,
        "kind": "function_plot",
        "schema_version": VISUAL_SCHEMA_VERSION,
        "origin": origin,
        "placement": placement,
        "spec": clean_spec,
        "computed": computed,
        "engine": {"name": VISUAL_ENGINE_NAME, "version": VISUAL_ENGINE_VERSION},
        "spec_hash": compute_spec_hash("function_plot", clean_spec),
        "caption": caption,
        "alt": safe_alt,
    }
    return validate_visual_block(block, require_spec=True)


def _interval_tex(a: float, b: float, a_tex: str, b_tex: str) -> str:
    left = r"-\infty" if a == -math.inf else a_tex
    right = r"+\infty" if b == math.inf else b_tex
    return f"({left}; {right})"


def function_facts(spec: dict[str, Any]) -> dict[str, Any]:
    """Exact, engine-computed features of the spec's function (the ground truth of its figure).

    Monotonicity intervals are maximal: stationary points without a sign change (x^3 at 0) are
    merged, poles never are (``(2x+1)/(x-1)`` is decreasing on each of two intervals). Numbers
    are floats (``±math.inf`` at the ends); every value also carries a TeX label for prompts.
    """
    fn_spec = spec.get("function") if isinstance(spec, dict) else None
    if not isinstance(fn_spec, dict):
        raise VisualContractError("invalid_math_spec")
    fclass = str(fn_spec.get("class") or "")
    expr, poles = _validate_function_class(parse_safe_math_expr(str(fn_spec.get("expr") or "")), fclass)
    deriv = sp.together(sp.diff(expr, _X))
    d_num, _ = sp.fraction(deriv)
    pole_vals = [float(p.evalf()) for p in poles]
    crit = [
        c for c in _real_roots_of_poly(sp.Poly(sp.expand(d_num), _X))
        if not any(abs(float(c.evalf()) - pv) < 1e-8 for pv in pole_vals)
    ]
    # Boundaries: (value, exact, is_pole), sorted.
    bounds = sorted(
        [(float(p.evalf()), p, True) for p in poles] + [(float(c.evalf()), c, False) for c in crit],
        key=lambda b: b[0],
    )
    edges = [-math.inf, *(b[0] for b in bounds), math.inf]
    signs: list[str] = []
    for a, b in pairwise(edges):
        probe = (b - 1.0) if a == -math.inf else (a + 1.0) if b == math.inf else 0.5 * (a + b)
        if a == -math.inf and b == math.inf:
            probe = 0.0
        dval = float(deriv.subs(_X, sp.Rational(str(round(probe, 6)))).evalf())
        signs.append("+" if dval > 0 else "-")
    tex = [r"-\infty", *(_sympy_to_safe_tex(b[1])[0] for b in bounds), r"+\infty"]

    # Merge across stationary points that keep the sign; never across a pole.
    runs: list[list[int]] = []  # [start_edge, end_edge, sign_index]
    for idx, sgn in enumerate(signs):
        if runs and signs[runs[-1][2]] == sgn and not bounds[idx - 1][2]:
            runs[-1][1] = idx + 1
        else:
            runs.append([idx, idx + 1, idx])
    increasing, decreasing = [], []
    for start, end, sidx in runs:
        entry = {"a": edges[start], "b": edges[end], "tex": _interval_tex(edges[start], edges[end], tex[start], tex[end])}
        (increasing if signs[sidx] == "+" else decreasing).append(entry)

    maxima, minima = [], []
    for idx, (xv, exact, is_pole) in enumerate(bounds):
        if is_pole or signs[idx] == signs[idx + 1]:
            continue
        yv = sp.simplify(expr.subs(_X, exact))
        point = {"x": xv, "y": float(yv.evalf()), "x_tex": tex[idx + 1], "y_tex": _sympy_to_safe_tex(yv)[0]}
        (maxima if signs[idx] == "+" else minima).append(point)

    asym = _compute_asymptotes(expr, fclass, poles)
    y_intercept = None
    if not any(abs(pv) < 1e-12 for pv in pole_vals):
        y_intercept = float(expr.subs(_X, 0).evalf())
    return {
        "class": fclass,
        "increasing": increasing,
        "decreasing": decreasing,
        "maxima": maxima,
        "minima": minima,
        "vertical_asymptotes": [a["x"] for a in asym if a["type"] == "v"],
        "horizontal_asymptotes": [a["y"] for a in asym if a["type"] == "h"],
        "oblique_asymptotes": [(a["slope"], a["intercept"]) for a in asym if a["type"] == "oblique"],
        "y_intercept": y_intercept,
    }


def _num_text(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def describe_function_facts(facts: dict[str, Any]) -> list[str]:
    """Vietnamese one-line-per-feature description of ``function_facts`` / ``table_facts``
    (for solver prompts); features the figure cannot show (``None``) are left out."""
    lines = []
    if facts["increasing"]:
        lines.append("Hàm số đồng biến trên: " + ", ".join(f"${i['tex']}$" for i in facts["increasing"]) + ".")
    if facts["decreasing"]:
        lines.append("Hàm số nghịch biến trên: " + ", ".join(f"${i['tex']}$" for i in facts["decreasing"]) + ".")
    if facts["maxima"] is not None and facts["minima"] is not None:
        for label, rows in (("cực đại", facts["maxima"]), ("cực tiểu", facts["minima"])):
            for p in rows:
                value = f", giá trị {label} $y = {p['y_tex']}$" if p.get("y_tex") is not None else ""
                lines.append(f"Hàm số đạt {label} tại $x = {p['x_tex']}${value}.")
        if not facts["maxima"] and not facts["minima"]:
            lines.append("Hàm số không có cực trị.")
    for xv in facts["vertical_asymptotes"] or []:
        lines.append(f"Tiệm cận đứng: $x = {_num_text(xv)}$.")
    for yv in facts["horizontal_asymptotes"] or []:
        lines.append(f"Tiệm cận ngang: $y = {_num_text(yv)}$.")
    for slope, intercept in facts["oblique_asymptotes"] or []:
        coeff = {"1": "", "-1": "-"}.get(_num_text(slope), _num_text(slope))
        tail = "" if abs(intercept) < 1e-12 else f" {'+' if intercept > 0 else '-'} {_num_text(abs(intercept))}"
        lines.append(f"Tiệm cận xiên: $y = {coeff}x{tail}$.")
    if facts["y_intercept"] is not None:
        lines.append(f"Đồ thị cắt trục tung tại điểm có tung độ $y = {_num_text(facts['y_intercept'])}$.")
    return lines


MAX_FUNCTION_VARIANTS = 4


def _ascii_expr(expr: sp.Expr) -> str:
    """ASCII form the parser accepts (``^`` for powers; a fraction as ``(num)/(den)``)."""
    num, den = sp.fraction(sp.together(expr))
    num, den = sp.expand(num), sp.expand(den)
    if den != 1 and sp.Poly(den, _X).LC() < 0:
        num, den = sp.expand(-num), sp.expand(-den)
    if den == 1:
        text = str(num)
    else:
        top = str(num) if num.is_Atom else f"({num})"
        text = f"{top}/({den})"
    return text.replace("**", "^")


def function_variants(fn_spec: dict[str, Any], *, count: int = 3) -> list[dict[str, Any]]:
    """Distractor functions for "which graph / table belongs to f?" questions.

    Classic transforms of the teacher's function, kept only when they stay in the same class,
    pass the parser's limits and differ from f and from each other: ``-f(x)``, ``f(-x)``, the
    middle coefficient's sign flipped (polynomials), ``f(x) ± 2``, ``f(x ∓ 1)``. Each entry is
    ``{"function": {"class", "expr"}, "label"}``; fewer than ``count`` when f has few variants.
    """
    if not isinstance(fn_spec, dict):
        raise VisualContractError("invalid_math_spec")
    if not 1 <= count <= MAX_FUNCTION_VARIANTS:
        raise VisualContractError("invalid_variant_count")
    fclass = str(fn_spec.get("class") or "")
    base, _ = _validate_function_class(parse_safe_math_expr(str(fn_spec.get("expr") or "")), fclass)
    base = sp.together(base)
    candidates: list[tuple[str, sp.Expr]] = [
        ("-f(x)", -base),
        ("f(-x)", base.subs(_X, -_X)),
    ]
    num, den = sp.fraction(base)
    if den == 1:
        poly = sp.Poly(sp.expand(num), _X)
        middle = 1 if fclass == "poly3" else 2
        coeff = poly.coeff_monomial(_X**middle)
        if coeff != 0:
            candidates.append(("đổi dấu hệ số của " + ("x" if middle == 1 else "x^2"),
                               sp.expand(num) - 2 * coeff * _X**middle))
    candidates += [
        ("f(x) + 2", base + 2),
        ("f(x) - 2", base - 2),
        ("f(x - 1)", base.subs(_X, _X - 1)),
        ("f(x + 1)", base.subs(_X, _X + 1)),
    ]
    chosen: list[sp.Expr] = [base]
    out: list[dict[str, Any]] = []
    for label, candidate in candidates:
        if len(out) == count:
            break
        try:
            text = _ascii_expr(candidate)
            parsed = parse_safe_math_expr(text)
            checked, _ = _validate_function_class(parsed, fclass)
        except (VisualContractError, ValueError, TypeError, ArithmeticError):
            continue
        if any(sp.simplify(checked - other) == 0 for other in chosen):
            continue
        chosen.append(checked)
        out.append({"function": {"class": fclass, "expr": text}, "label": label})
    return out


def verify_math_visual_claim(
    computed: dict[str, Any], *, expected_extrema_count: int | None = None, expected_asymptotes: int | None = None
) -> bool:
    """Deterministic helper checking quantitative features against frozen ``computed`` truth."""
    if expected_extrema_count is not None and "d_marks" in computed:
        extrema = 0
        arrows = computed.get("arrows") or []
        d_marks = computed.get("d_marks") or []
        for idx in range(1, len(d_marks) - 1):
            if d_marks[idx] == "0" and idx < len(arrows) and arrows[idx - 1] != arrows[idx]:
                extrema += 1
        if extrema != expected_extrema_count:
            return False
    return not (
        expected_asymptotes is not None
        and "asymptotes" in computed
        and len(computed["asymptotes"]) != expected_asymptotes
    )
