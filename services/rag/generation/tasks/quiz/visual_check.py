"""Deterministic check of an item's answer key against its engine-built math or chem figure.

An AI item may carry a ``variation_table`` / ``function_plot`` / ``chem_structure`` block
computed by ``rag.visual``. The model writes the key from mental arithmetic; this module
recomputes the figure's features (``function_facts`` / ``table_facts`` / ``chem_facts``) and
compares them with the key, every distractor and every true/false statement it can read. It
is conservative: a question about a transformed function (``f(x+1)``, ``g(x)``, ``|f(x)|``,
``f'(x)``), a parameter, or any option it cannot parse gets no verdict instead of a guess.

Verdicts are reject codes for ``checks_verifier``:
  * ``visual_key_mismatch``       the key contradicts the figure
  * ``visual_distractor_true``    a distractor is also correct for the figure
  * ``visual_statement_mismatch`` a true/false statement's truth contradicts the figure
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from ....visual import chem_facts, describe_chem_facts, normalize_formula
from ...grounding.safe_math import MathError, evaluate, normalize_latex_numeric

_MATH_KINDS = ("variation_table", "function_plot")
# Set while ``visual_answer_check`` runs: flipped to True when the key was actually
# confirmed against the figure (not merely "nothing contradicted it").
_CONFIRMED: ContextVar[list[bool] | None] = ContextVar("visual_key_confirmed", default=None)


def _confirm(ok: bool = True) -> None:
    box = _CONFIRMED.get()
    if box is not None and ok:
        box[0] = True
_TOL = 1e-6

# Questions whose answer is not a direct property of the drawn math figure.
_TRANSFORM_OR_PARAM_RE = re.compile(
    r"f\s*\(\s*(?!x\s*\))|(?<![a-z\\])[gh]\s*\(|f\s*'|f\s*\^\s*\{?\s*\\prime|f\s*\\prime|\|"
    r"|tham số|bất phương trình"
)
_EXTENDED_MATH_CUE_RE = re.compile(
    r"phương trình|giá trị lớn nhất|giá trị nhỏ nhất|trên đoạn|nghiệm"
)
_NEGATION_RE = re.compile(r"(?<!\w)(?:sai|không|ngoại trừ|trừ)(?!\w)")
_MATH_SPAN_RE = re.compile(r"\$([^$]+)\$")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


def _fold_positive_domain(text: str) -> str:
    """Ignore ``không xác định`` (undefined point) when checking whether a stem is negated."""
    return _fold(text).replace("không xác định", " ")


# --------------------------------------------------------------------------- intent

def _intent(text: str) -> str | None:
    """The single feature a math stem or statement asks about, or None when unclear."""
    t = _fold(text)
    found: set[str] = set()
    if "tiệm cận đứng" in t:
        found.add("vasym")
    if "tiệm cận ngang" in t:
        found.add("hasym")
    if "tiệm cận xiên" in t:
        found.add("oasym")
    if "điểm cực trị" in t and ("bao nhiêu" in t or "số điểm" in t or "mấy" in t):
        found.add("n_extrema")
    for word, tag in (("cực đại", "max"), ("cực tiểu", "min")):
        if word not in t:
            continue
        if re.search(rf"giá trị {word}|{word} (?:của hàm số )?bằng|y_\{{?{'cđ' if tag == 'max' else 'ct'}", t):
            found.add(f"{tag}_y")
        elif re.search(rf"điểm {word} của đồ thị", t):
            found.add(f"{tag}_pt")
        elif re.search(rf"điểm {word}|đạt {word} tại|x_\{{?{'cđ' if tag == 'max' else 'ct'}", t):
            found.add(f"{tag}_x")
    if "đồng biến" in t:
        found.add("inc")
    if "nghịch biến" in t:
        found.add("dec")
    return found.pop() if len(found) == 1 else None


# --------------------------------------------------------------------------- parsing

def _clean(text: str) -> str:
    t = unicodedata.normalize("NFC", text)
    t = t.replace("$", " ").replace("−", "-").replace("–", "-").replace("∞", r"\infty")
    t = re.sub(r"\\(?:left|right|big|Big|bigl|bigr|Bigl|Bigr)(?![A-Za-z])", "", t)
    t = re.sub(r"\\[,;:! ]", " ", t)
    return t.strip().rstrip(".")


def _number(text: str) -> float | None:
    t = text.strip()
    if "=" in t:
        t = t.rsplit("=", 1)[1]
    t = t.strip().rstrip(".;,")
    if not t or re.search(r"[^\W\d_]", re.sub(r"\\[A-Za-z]+", "", t)):
        return None  # a variable or a word is left: not a plain number
    try:
        value = evaluate(normalize_latex_numeric(t))
    except MathError:
        return None
    return value if math.isfinite(value) else None


def _endpoint(text: str) -> float | None:
    t = text.replace(" ", "")
    if t in (r"-\infty", "-oo"):
        return -math.inf
    if t in (r"+\infty", r"\infty", "+oo", "oo"):
        return math.inf
    return _number(t)


_PAIR_RE = re.compile(r"([\(\[\]])\s*([^;\(\)\[\]]+?)\s*;\s*([^;\(\)\[\]]+?)\s*([\)\]\[])")


def _pairs(text: str) -> list[tuple[str, float, float, str]]:
    out = []
    for m in _PAIR_RE.finditer(_clean(text)):
        a, b = _endpoint(m.group(2)), _endpoint(m.group(3))
        if a is None or b is None:
            return []  # one unreadable pair makes the whole text unreadable
        out.append((m.group(1), a, b, m.group(4)))
    return out


def _interval(text: str) -> tuple[float, float, bool, bool] | None:
    """The one interval written in ``text``: (a, b, a_closed, b_closed)."""
    t = _clean(text)
    if re.search(r"\\cup|∪|\\setminus|\\backslash", t):
        return None
    if re.fullmatch(r"(?:\\mathbb\s*\{?R\}?|ℝ|R)", t.strip()) or re.search(r"\\mathbb\s*\{?R\}?|ℝ", t):
        return (-math.inf, math.inf, False, False)
    pairs = _pairs(t)
    if len(pairs) != 1:
        return None
    left, a, b, right = pairs[0]
    if not a < b:
        return None
    return a, b, left == "[", right == "]"


def _point(text: str) -> tuple[float, float] | None:
    pairs = _pairs(text)
    if len(pairs) != 1 or pairs[0][0] != "(" or pairs[0][3] != ")":
        return None
    _, a, b, _ = pairs[0]
    return (a, b) if math.isfinite(a) and math.isfinite(b) else None


def _line(text: str) -> tuple[float, float] | None:
    """``y = mx + n`` as (m, n)."""
    t = _clean(text)
    if "=" not in t:
        return None
    rhs = t.rsplit("=", 1)[1].strip()
    if "x" not in rhs:
        return None
    try:
        norm = normalize_latex_numeric(rhs)
    except MathError:
        return None
    norm = re.sub(r"(\d|\))\s*x", r"\1*x", norm)
    if re.search(r"[a-wyz]", norm.replace("sqrt", "").replace("pi", "")):
        return None
    try:
        n = evaluate(norm.replace("x", "(0)"))
        m = evaluate(norm.replace("x", "(1)")) - n
        if not math.isclose(evaluate(norm.replace("x", "(2)")), 2 * m + n, abs_tol=1e-9):
            return None  # not linear
    except MathError:
        return None
    return m, n


def _statement_value(text: str, reader: Callable[[str], Any]) -> Any:
    """Read a value out of a full sentence: its only math span, else the tail after bằng/là/tại/có."""
    spans = [s for s in _MATH_SPAN_RE.findall(text) if reader(s) is not None]
    if len(spans) == 1:
        return reader(spans[0])
    if spans:
        return None
    m = re.search(r"(?:bằng|là|tại|trên|có)\s+(.+)$", unicodedata.normalize("NFC", text).strip())
    return reader(m.group(1)) if m else None


# --------------------------------------------------------------------------- f(x)=c roots & segment extrema

_ROOT_COUNT_CUE_RE = re.compile(
    r"(?:số nghiệm|bao nhiêu nghiệm|có mấy nghiệm|"
    r"có\s+(?:(?:đúng|tất cả|duy nhất)\s+)?(?:\d+|vô|một|hai|ba|bốn|năm|sáu)\s+nghiệm|vô nghiệm|nghiệm duy nhất)"
)
_UNSUPPORTED_ROOT_STMT_RE = re.compile(r"ít nhất|nhiều nhất|tối thiểu|tối đa|dương|âm|trên khoảng|trên đoạn|thuộc")
_FX_TOKEN_RE = re.compile(r"f\s*\(\s*x\s*\)")
_LINEAR_FX_UNBRACED_RE = re.compile(
    r"([^=,.;?!$\n]*?f\s*\(\s*x\s*\)[^=,.;?!$\n]*=\s*[-+−\d\s*/^().\\{}f(x)]+)"
)


def _eval_linear_u(expr: str) -> tuple[float, float] | None:
    """Evaluate a linear expression in dummy variable ``u`` as ``(slope, intercept)``."""
    try:
        norm = normalize_latex_numeric(_clean(expr))
    except MathError:
        return None
    norm = re.sub(r"(\d|\))\s*u", r"\1*u", norm)
    if re.search(r"[a-tv-z]", norm.replace("sqrt", "").replace("pi", "")):
        return None
    try:
        c = evaluate(norm.replace("u", "(0)"))
        m = evaluate(norm.replace("u", "(1)")) - c
        if not math.isclose(evaluate(norm.replace("u", "(2)")), 2.0 * m + c, abs_tol=1e-9):
            return None
    except MathError:
        return None
    if not (math.isfinite(m) and math.isfinite(c)):
        return None
    return m, c


def _solve_fx_const_eq(raw_eq: str) -> float | None:
    if raw_eq.count("=") != 1:
        return None
    lhs_raw, rhs_raw = raw_eq.split("=", 1)
    lhs_u = _eval_linear_u(_FX_TOKEN_RE.sub("u", lhs_raw))
    rhs_u = _eval_linear_u(_FX_TOKEN_RE.sub("u", rhs_raw))
    if lhs_u is None or rhs_u is None:
        return None
    slope = lhs_u[0] - rhs_u[0]
    if abs(slope) <= 1e-9:
        return None
    target = (rhs_u[1] - lhs_u[1]) / slope
    return target if math.isfinite(target) else None


def _extract_fx_const_target(text: str) -> float | None:
    """Extract target constant ``c`` from a linear constant equation like ``2f(x) - 3 = 0``."""
    folded = _fold(text)
    if _TRANSFORM_OR_PARAM_RE.search(folded) or _UNSUPPORTED_ROOT_STMT_RE.search(folded):
        return None
    if not _ROOT_COUNT_CUE_RE.search(folded):
        return None

    spans = [s for s in _MATH_SPAN_RE.findall(text) if "=" in s and _FX_TOKEN_RE.search(s)]
    candidates = [val for eq in spans if (val := _solve_fx_const_eq(eq)) is not None]
    if not candidates:
        unbraced = [m.group(1) for m in _LINEAR_FX_UNBRACED_RE.finditer(text)]
        candidates = [val for eq in unbraced if (val := _solve_fx_const_eq(eq)) is not None]
    return candidates[0] if len(candidates) == 1 else None


_ROOT_WORD_MAP = {"vô nghiệm": 0, "duy nhất": 1, "một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6}


def _claimed_root_count(text: str) -> int | None:
    t = _fold(text)
    if "vô nghiệm" in t:
        return 0
    m = re.search(
        r"\bcó\s+(?:(?:đúng|tất\s+cả)\s+)?(?:(duy\s+nhất)|(\d+|một|hai|ba|bốn|năm|sáu)(?:\s+(?:duy\s+nhất))?)\s+nghiệm\b",
        t,
    )
    if m:
        if m.group(1):
            return 1
        tok = m.group(2)
        return int(tok) if tok.isdigit() else _ROOT_WORD_MAP.get(tok)
    if "nghiệm duy nhất" in t:
        return 1
    return None


def _variation_computed(block: dict) -> dict[str, Any] | None:
    kind = block.get("kind")
    if kind == "variation_table":
        computed = block.get("computed")
        if not isinstance(computed, dict) or computed.get("rows") == ["sign"] or not computed.get("ys"):
            return None
        return computed
    if kind == "function_plot" and isinstance(block.get("spec"), dict) and "function" in block["spec"]:
        try:
            from ....visual import build_variation_table_block

            return build_variation_table_block(block["spec"])["computed"]
        except (ImportError, ValueError, TypeError, ArithmeticError, NotImplementedError):
            return None
    return None


def _y_endpoint_val(entry: dict[str, Any], side: str | None = None) -> float | None:
    node = entry[side] if side and entry.get("kind") == "jump" else entry
    v = node.get("v") if isinstance(node, dict) else None
    return _endpoint(_clean(v)) if isinstance(v, str) else None


def count_variation_roots(computed: dict[str, Any], target: float) -> int | None:
    """Count real solutions of ``f(x) = target`` across all monotonic branches of a variation table."""
    xs = computed.get("xs") or []
    d_marks = computed.get("d_marks") or []
    ys = computed.get("ys") or []
    n = len(xs)
    if n < 2 or len(ys) != n or len(d_marks) != n:
        return None
    total = 0
    for idx in range(n - 1):
        start = _y_endpoint_val(ys[idx], "right")
        end = _y_endpoint_val(ys[idx + 1], "left")
        if start is None or end is None:
            return None
        lo, hi = min(start, end), max(start, end)
        if lo + _TOL < target < hi - _TOL:
            total += 1
    for idx in range(n):
        if d_marks[idx] == "d" or ys[idx].get("kind") != "value":
            continue
        x_val = _endpoint(_clean(xs[idx].get("exact") or ""))
        if x_val is None or not math.isfinite(x_val):
            continue
        y_val = _y_endpoint_val(ys[idx])
        if y_val is None or not math.isfinite(y_val):
            return None
        if _close(y_val, target):
            total += 1
    return total


def _extract_segment_extremum_query(text: str) -> tuple[str, float, float] | None:
    t = _fold(text)
    if _TRANSFORM_OR_PARAM_RE.search(t):
        return None
    has_max = "giá trị lớn nhất" in t
    has_min = "giá trị nhỏ nhất" in t
    if has_max == has_min or "trên đoạn" not in t:
        return None
    pairs = list(dict.fromkeys(_pairs(text)))
    if len(pairs) != 1 or pairs[0][0] != "[" or pairs[0][3] != "]":
        return None
    _, a, b, _ = pairs[0]
    if not (math.isfinite(a) and math.isfinite(b) and a < b):
        return None
    return ("seg_max" if has_max else "seg_min"), a, b


def _compute_segment_extremum(block: dict, a: float, b: float, want: str) -> float | None:
    spec = block.get("spec")
    if isinstance(spec, dict) and isinstance(spec.get("function"), dict):
        try:
            import sympy as sp

            from ....visual.math_engine import (
                _X,
                _real_roots_of_poly,
                _validate_function_class,
                parse_safe_math_expr,
            )

            fn_spec = spec["function"]
            expr, poles = _validate_function_class(
                parse_safe_math_expr(str(fn_spec.get("expr") or "")),
                str(fn_spec.get("class") or ""),
            )
            if any(a - _TOL <= float(p.evalf()) <= b + _TOL for p in poles):
                return None
            deriv = sp.together(sp.diff(expr, _X))
            d_num, _ = sp.fraction(deriv)
            crit = _real_roots_of_poly(sp.Poly(sp.expand(d_num), _X))
            xs_probe: list[sp.Expr] = [sp.Rational(str(a)), sp.Rational(str(b))]
            for c in crit:
                cf = float(c.evalf())
                if a + _TOL < cf < b - _TOL:
                    xs_probe.append(c)
            vals = [float(expr.subs(_X, pt).evalf()) for pt in xs_probe]
        except (ImportError, ValueError, TypeError, ArithmeticError, NotImplementedError):
            return None
        if not vals or any(not math.isfinite(v) for v in vals):
            return None
        return max(vals) if want == "seg_max" else min(vals)

    computed = _variation_computed(block)
    if computed is None:
        return None
    xs = computed.get("xs") or []
    d_marks = computed.get("d_marks") or []
    ys = computed.get("ys") or []
    x_nums = [_endpoint(_clean(entry.get("exact") or "")) for entry in xs]
    ia = next((i for i, xv in enumerate(x_nums) if xv is not None and math.isfinite(xv) and _close(xv, a)), None)
    ib = next((i for i, xv in enumerate(x_nums) if xv is not None and math.isfinite(xv) and _close(xv, b)), None)
    if ia is None or ib is None or ia >= ib:
        return None
    vals: list[float] = []
    for idx in range(ia, ib + 1):
        if d_marks[idx] == "d" or ys[idx].get("kind") != "value":
            return None
        v = _y_endpoint_val(ys[idx])
        if v is None or not math.isfinite(v):
            return None
        vals.append(v)
    return max(vals) if want == "seg_max" else min(vals)


# --------------------------------------------------------------------------- truth

def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=_TOL, abs_tol=_TOL)


def _in(value: float, values: list[float]) -> bool:
    return any(_close(value, v) for v in values)


def _within(
    claim: tuple[float, float, bool, bool], runs: list[dict], poles: list[float], breaks: list[float]
) -> bool | None:
    a, b, a_closed, b_closed = claim
    if any(a + _TOL < x < b - _TOL for x in breaks):
        return None  # crosses a sign-table point where f may be undefined: unknown
    for run in runs:
        lo, hi = run["a"], run["b"]
        if lo - _TOL <= a and b <= hi + _TOL:
            if a_closed and _close(a, lo) and _in(lo, poles):
                continue
            if b_closed and _close(b, hi) and _in(hi, poles):
                continue
            return True
    return False


def _reader(intent: str) -> Callable[[str], Any]:
    if intent in ("inc", "dec"):
        return _interval
    if intent in ("max_pt", "min_pt"):
        return _point
    if intent == "oasym":
        return _line
    return _number


def _truth(intent: str, value: Any, facts: dict[str, Any]) -> bool | None:
    """True / False against the facts; None when the value or the needed feature is unknown
    (a sign table has no values, extrema or asymptotes it cannot show)."""
    if value is None:
        return None
    poles = facts["vertical_asymptotes"] or []
    breaks = facts.get("breaks") or []
    if intent == "inc":
        return _within(value, facts["increasing"], poles, breaks)
    if intent == "dec":
        return _within(value, facts["decreasing"], poles, breaks)
    if intent in ("n_extrema", "max_y", "min_y", "max_x", "min_x", "max_pt", "min_pt"):
        if facts["maxima"] is None or facts["minima"] is None:
            return None
        if intent == "n_extrema":
            return _close(value, len(facts["maxima"]) + len(facts["minima"]))
        rows = facts["maxima" if intent.startswith("max") else "minima"]
        if intent.endswith("_x"):
            return _in(value, [p["x"] for p in rows])
        if any(p["y"] is None for p in rows):
            return None
        if intent.endswith("_y"):
            return _in(value, [p["y"] for p in rows])
        return any(_close(value[0], p["x"]) and _close(value[1], p["y"]) for p in rows)
    key = {"vasym": "vertical_asymptotes", "hasym": "horizontal_asymptotes", "oasym": "oblique_asymptotes"}
    if intent in key:
        known = facts[key[intent]]
        if known is None:
            return None
        if intent == "oasym":
            return any(_close(value[0], s) and _close(value[1], c) for s, c in known)
        return _in(value, known)
    return None


# --------------------------------------------------------------------------- chem checking

def _chem_visual(item: dict) -> dict | None:
    found = [
        b
        for b in item.get("blocks") or []
        if isinstance(b, dict)
        and b.get("kind") == "chem_structure"
        and isinstance(b.get("computed"), dict)
        and b.get("placement", "stem") == "stem"
    ]
    return found[0] if len(found) == 1 else None


_CHEM_WRAPPER_CMD_RE = re.compile(r"\\(?:ce|mathrm|text|mathbf)\s*\{([^{}]*)\}")
_FORMULA_TOKEN_RE = re.compile(r"(?:[A-Z][a-z]?\d*|[()]\d*)+")


def _formula_reader(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    s = unicodedata.normalize("NFC", text).strip().replace("$", "")
    prev = None
    while prev != s:
        prev = s
        s = _CHEM_WRAPPER_CMD_RE.sub(r"\1", s)
    s = re.sub(r"_\{(\d+)\}|_(\d)", lambda m: m.group(1) or m.group(2), s)
    s = re.sub(r"\s+", "", s)
    if not s or not any(ch.isupper() for ch in s) or not _FORMULA_TOKEN_RE.fullmatch(s):
        return None
    norm = normalize_formula(s)
    return norm or None


def _chem_intent(text: str) -> str | None:
    t = _fold(text)
    found: set[str] = set()
    if "công thức phân tử" in t:
        found.add("chem_formula")
    if "phân tử khối" in t or "khối lượng mol" in t:
        found.add("chem_molar_mass")
    if re.search(r"liên kết\s*(?:pi|π|\\pi)(?!\w)", t):
        found.add("chem_pi")
    if re.search(r"\bsố\s+vòng\b", t):
        found.add("chem_rings")
    if "độ bất bão hòa" in t:
        found.add("chem_k")
    if re.search(r"\bsố\s+nguyên\s+tử\s+(?:cacbon|carbon|c)\b", t):
        found.add("chem_c")
    if re.search(r"\bsố\s+nguyên\s+tử\s+(?:hiđro|hi-đro|hydro|hydrogen|h)\b", t):
        found.add("chem_h")
    if re.search(r"\bsố\s+nguyên\s+tử\s+(?:oxi|oxy|oxygen|o)\b", t):
        found.add("chem_o")
    if re.search(r"\bsố\s+nguyên\s+tử\s+(?:nitơ|nitrogen|n)\b", t):
        found.add("chem_n")
    if re.search(r"\bnhóm\s+(?:chức\s+)?(?:cacboxyl|carboxyl)\b|(?:^|[^\w-])(?:-?cooh)\b", t):
        found.add("chem_cooh")
    if re.search(r"\bnhóm\s+(?:chức\s+)?(?:este|ester)\b|(?:^|[^\w-])(?:-?coo-?)(?!h)\b", t):
        found.add("chem_ester")
    if re.search(r"\bnhóm\s+(?:chức\s+)?(?:hiđroxyl|hydroxyl)\b|(?:^|[^\w-])(?:-oh)\b", t):
        found.add("chem_oh")
    if re.search(r"\bnhóm\s+(?:chức\s+)?amino\b|(?:^|[^\w-])(?:-?nh_?\{?2\}?)\b", t):
        found.add("chem_nh2")
    return found.pop() if len(found) == 1 else None


def _chem_reader(intent: str) -> Callable[[str], Any]:
    return _formula_reader if intent == "chem_formula" else _number


def _chem_truth(intent: str, value: Any, facts: dict[str, Any], *, raw_text: str = "") -> bool | None:
    if value is None or not facts:
        return None
    if intent == "chem_formula":
        return value == normalize_formula(facts["formula"])
    if intent == "chem_molar_mass":
        return _close(value, float(facts["molar_mass"]))
    if intent == "chem_pi":
        return _close(value, float(facts["pi_bonds"]))
    if intent == "chem_rings":
        return _close(value, float(facts["ring_count"]))
    if intent == "chem_k":
        return _close(value, float(facts["degree_of_unsaturation"]))
    atom_map = {"chem_c": "C", "chem_h": "H", "chem_o": "O", "chem_n": "N"}
    if intent in atom_map:
        return _close(value, float(facts["atom_counts"].get(atom_map[intent], 0)))
    groups = facts.get("functional_groups") or {}
    if intent == "chem_cooh":
        return _close(value, float(groups.get("carboxyl", 0)))
    if intent == "chem_ester":
        return _close(value, float(groups.get("ester", 0)))
    if intent == "chem_nh2":
        return _close(value, float(groups.get("primary_amine", 0)))
    if intent == "chem_oh":
        folded = _fold(raw_text)
        if groups.get("carboxyl", 0) and not any(
            kw in folded for kw in ("hiđroxyl", "hydroxyl", "ancol", "phenol")
        ):
            return None
        return _close(value, float(groups.get("alcohol_oh", 0) + groups.get("phenol_oh", 0)))
    return None


def _chem_claim_truth(text: str, facts: dict[str, Any]) -> bool | None:
    folded = _fold_positive_domain(text)
    if _NEGATION_RE.search(folded):
        return None
    intent = _chem_intent(text)
    if intent is None:
        return None
    reader = _chem_reader(intent)
    val = _statement_value(text, reader)
    return _chem_truth(intent, val, facts, raw_text=text)


# --------------------------------------------------------------------------- item level

def math_visual(item: dict) -> dict | None:
    """The item's single engine-built math figure (with its spec), else None."""
    found = [
        b for b in item.get("blocks") or []
        if isinstance(b, dict) and b.get("kind") in _MATH_KINDS and isinstance(b.get("spec"), dict)
        and b.get("placement", "stem") == "stem"
    ]
    return found[0] if len(found) == 1 else None


def _facts(block: dict) -> dict[str, Any] | None:
    """What the figure shows: a declared table's own facts, or the spec function's facts
    reduced to the derivative's signs when the figure is a sign table only."""
    spec = block["spec"]
    try:
        if "manual" in spec:
            from ....visual import table_facts

            return table_facts(spec)
        from ....visual import function_facts

        facts = function_facts(spec)
    except (ImportError, ValueError, TypeError, ArithmeticError, NotImplementedError):
        return None
    if block.get("kind") == "variation_table" and list(spec.get("rows") or []) == ["sign"]:
        facts = {
            **facts,
            "maxima": [{**p, "y": None, "y_tex": None} for p in facts["maxima"]],
            "minima": [{**p, "y": None, "y_tex": None} for p in facts["minima"]],
            "vertical_asymptotes": None,
            "horizontal_asymptotes": None,
            "oblique_asymptotes": None,
            "y_intercept": None,
        }
    return facts


def _variation_extrema_count(computed: dict[str, Any]) -> int | None:
    if computed.get("rows") == ["sign"]:
        return None
    d_marks = computed.get("d_marks") or []
    arrows = computed.get("arrows") or []
    count = 0
    for idx in range(1, len(d_marks) - 1):
        if d_marks[idx] == "0" and idx < len(arrows) and arrows[idx - 1] != arrows[idx]:
            count += 1
    return count


def visual_support_text(item: dict) -> str:
    """Plain-text numeric & chemical facts extracted from student-visible visual blocks (pure stdlib).

    Used by ``checks.deterministic_flags`` so numbers that visibly come from an engine-built
    stem/option figure (e.g. extremum coordinates, molar mass, atom counts) are not falsely flagged
    as ``key_number_not_in_source``. Never imports SymPy.
    """
    tokens: list[str] = []
    for block in item.get("blocks") or []:
        if not isinstance(block, dict) or block.get("placement", "stem") == "solution":
            continue
        kind = block.get("kind")
        computed = block.get("computed") if isinstance(block.get("computed"), dict) else None
        if computed is None:
            continue
        if kind == "variation_table":
            for entry in computed.get("xs") or []:
                if isinstance(entry, dict):
                    for key in ("tex", "exact"):
                        raw = str(entry.get(key) or "").strip()
                        if raw and "inf" not in raw and r"\infty" not in raw:
                            tokens.append(f"${raw}$" if "\\" in raw else raw)
            for y_cell in computed.get("ys") or []:
                if not isinstance(y_cell, dict):
                    continue
                if y_cell.get("kind") == "jump":
                    for side in ("left", "right"):
                        val = str((y_cell.get(side) or {}).get("v") or "").strip()
                        if val and "inf" not in val and r"\infty" not in val:
                            tokens.append(f"${val}$" if "\\" in val else val)
                else:
                    val = str(y_cell.get("v") or "").strip()
                    if val and "inf" not in val and r"\infty" not in val:
                        tokens.append(f"${val}$" if "\\" in val else val)
            extrema = _variation_extrema_count(computed)
            if extrema is not None:
                tokens.append(f"{extrema} điểm cực trị")
            d_marks = computed.get("d_marks") or []
            vert_count = d_marks.count("d")
            if vert_count > 0:
                tokens.append(f"{vert_count} tiệm cận đứng")
        elif kind == "function_plot":
            for pt in computed.get("points") or []:
                if isinstance(pt, dict):
                    if isinstance(pt.get("x"), (int, float)):
                        tokens.append(str(pt["x"]).rstrip("0").rstrip(".") or "0")
                    if isinstance(pt.get("y"), (int, float)):
                        tokens.append(str(pt["y"]).rstrip("0").rstrip(".") or "0")
            asym_list = computed.get("asymptotes") or []
            for asym in asym_list:
                if not isinstance(asym, dict):
                    continue
                for key in ("x", "y", "slope", "intercept"):
                    if isinstance(asym.get(key), (int, float)):
                        tokens.append(str(asym[key]).rstrip("0").rstrip(".") or "0")
            ticks = computed.get("ticks") or {}
            for axis in ("x", "y"):
                for val in ticks.get(axis) or []:
                    if isinstance(val, (int, float)):
                        tokens.append(str(val).rstrip("0").rstrip(".") or "0")
            if asym_list:
                tokens.append(f"{len(asym_list)} tiệm cận")
        elif kind == "chem_structure":
            facts = chem_facts(block)
            tokens.extend(describe_chem_facts(facts))
    return "\n".join(tokens)


def block_figure_lines(block: dict) -> list[str]:
    """What the student (or solution) reads off one visual block, as plain/TeX lines."""
    if not isinstance(block, dict):
        return []
    lines: list[str] = []
    if block.get("kind") in _MATH_KINDS and isinstance(block.get("spec"), dict):
        facts = _facts(block)
        if facts is None:
            return []
        from ....visual import describe_function_facts

        if block["kind"] == "function_plot":
            label = "Đồ thị của hàm số y = f(x)"
        elif list(block["spec"].get("rows") or []) == ["sign"]:
            label = "Bảng xét dấu đạo hàm f'(x)"
        else:
            label = "Bảng biến thiên của hàm số y = f(x)"
        lines.append(f"{label} cho thấy:")
        lines.extend(describe_function_facts(facts))
    elif block.get("kind") == "chem_structure" and isinstance(block.get("computed"), dict):
        spec = block.get("spec") if isinstance(block.get("spec"), dict) else {}
        smiles = spec.get("smiles") or ""
        facts = chem_facts(block)
        header = "Hình vẽ công thức cấu tạo của một chất" + (f" (SMILES {smiles})" if smiles else "") + " có:"
        lines.append(header)
        lines.extend(describe_chem_facts(facts))
    return lines


def figure_lines(item: dict) -> list[str]:
    """What the student reads off the item's figure, as text for the generator/verifier/solver."""
    lines: list[str] = []
    for block in item.get("blocks") or []:
        if not isinstance(block, dict) or block.get("placement", "stem") != "stem":
            continue
        lines.extend(block_figure_lines(block))
    return lines


_CLAIM_STEM_RE = re.compile(r"(?:mệnh đề|khẳng định|phát biểu)[^?.]*\bđúng\b")
_NEG_CLAIM_STEM_RE = re.compile(
    r"(?:mệnh đề|khẳng định|phát biểu)[^?.]*\b(?:sai|không\s+đúng|không\s+chính\s+xác)\b"
)


def _claim_truth(text: str, facts: dict[str, Any], block: dict | None = None) -> bool | None:
    """Truth of one self-contained claim (an option or a statement), None when unreadable."""
    folded = _fold_positive_domain(text)
    if _NEGATION_RE.search(folded) or _TRANSFORM_OR_PARAM_RE.search(folded):
        return None
    if block is not None and (target := _extract_fx_const_target(text)) is not None:
        claimed_cnt = _claimed_root_count(text)
        computed = _variation_computed(block)
        actual_cnt = count_variation_roots(computed, target) if computed is not None else None
        if claimed_cnt is not None and actual_cnt is not None:
            return actual_cnt == claimed_cnt
        return None
    if block is not None and (seg := _extract_segment_extremum_query(text)) is not None:
        want, a, b = seg
        expected_val = _compute_segment_extremum(block, a, b, want)
        claimed_val = _statement_value(text, _number)
        if expected_val is not None and claimed_val is not None:
            return _close(claimed_val, expected_val)
        return None
    if _EXTENDED_MATH_CUE_RE.search(folded):
        return None
    intent = _intent(text)
    if intent is None or not facts:
        return None
    return _truth(intent, _statement_value(text, _reader(intent)), facts)


def _choice_keys(item: dict) -> list[str]:
    return [item["correct_answer"]] if item["type"] == "single_choice" else list(item.get("correct_answers") or [])


def _choice_verdict(item: dict, truth: Callable[[str], bool | None]) -> str | None:
    key_truths = [truth(k) for k in _choice_keys(item)]
    if any(t is False for t in key_truths):
        return "visual_key_mismatch"
    if any(truth(d["text"]) is True for d in item.get("distractors") or []):
        return "visual_distractor_true"
    _confirm(bool(key_truths) and all(t is True for t in key_truths))
    return None


def _negated_choice_verdict(item: dict, truth: Callable[[str], bool | None]) -> str | None:
    """Inverted check for negative ``single_choice`` stems (key must be FALSE, distractors TRUE)."""
    key_truths = [truth(k) for k in _choice_keys(item)]
    if any(t is True for t in key_truths):
        return "visual_key_mismatch"
    if any(truth(d["text"]) is False for d in item.get("distractors") or []):
        return "visual_distractor_true"
    _confirm(bool(key_truths) and all(t is False for t in key_truths))
    return None


def _check_chem_visual(item: dict, block: dict) -> str | None:
    kind = item.get("type")
    if kind not in ("single_choice", "multiple_choice", "short_answer", "true_false_4"):
        return None
    facts = chem_facts(block)
    if kind == "true_false_4":
        decided = []
        for statement in item.get("statements") or []:
            truth = _chem_claim_truth(statement.get("text") or "", facts)
            if truth is not None and truth != bool(statement.get("truth")):
                return "visual_statement_mismatch"
            decided.append(truth is not None)
        _confirm(bool(decided) and all(decided))
        return None

    stem = item.get("stem") or ""
    folded = _fold_positive_domain(stem)
    is_negated = bool(_NEGATION_RE.search(folded))
    if kind != "single_choice" and is_negated:
        return None
    claim_pos = not is_negated and kind != "short_answer" and bool(_CLAIM_STEM_RE.search(folded))
    claim_neg = is_negated and kind == "single_choice" and bool(_NEG_CLAIM_STEM_RE.search(folded))
    if claim_pos:
        return _choice_verdict(item, lambda text: _chem_claim_truth(text, facts))
    if claim_neg:
        return _negated_choice_verdict(item, lambda text: _chem_claim_truth(text, facts))

    intent = _chem_intent(stem)
    if intent is None:
        return None
    reader = _chem_reader(intent)
    if kind == "short_answer":
        answer = item.get("answer") or {}
        if intent == "chem_formula":
            if answer.get("kind") != "text":
                return None
            val = reader(str(answer.get("value") or ""))
        else:
            if answer.get("kind") != "number":
                return None
            val = float(answer["value_number"])
        verdict = _chem_truth(intent, val, facts, raw_text=stem)
        if verdict is False:
            return "visual_key_mismatch"
        _confirm(verdict is True)
        return None

    if is_negated:
        return _negated_choice_verdict(item, lambda text: _chem_truth(intent, reader(text), facts, raw_text=stem))
    return _choice_verdict(item, lambda text: _chem_truth(intent, reader(text), facts, raw_text=stem))


def has_visual_figure(item: dict) -> bool:
    """True when the item carries a math or chemistry figure its key could depend on."""
    return math_visual(item) is not None or _chem_visual(item) is not None


def visual_answer_check(item: dict) -> tuple[str | None, bool]:
    """``(reject_code, key_confirmed)``: a figure the checker cannot read gives ``(None, False)``."""
    box = [False]
    token = _CONFIRMED.set(box)
    try:
        code = check_visual_answer(item)
    finally:
        _CONFIRMED.reset(token)
    return code, bool(box[0]) and code is None


def check_visual_answer(item: dict) -> str | None:
    """A reject code when the key/options/statements contradict the item's math or chem figure."""
    kind = item.get("type")
    if kind not in ("single_choice", "multiple_choice", "short_answer", "true_false_4"):
        return None

    block = math_visual(item)
    if block is None:
        chem_blk = _chem_visual(item)
        return _check_chem_visual(item, chem_blk) if chem_blk is not None else None

    if kind == "true_false_4":
        if _TRANSFORM_OR_PARAM_RE.search(_fold(item.get("context") or "")):
            return None
        facts: dict[str, Any] | None = None
        decided = []
        for statement in item.get("statements") or []:
            stmt_text = statement.get("text") or ""
            if facts is None and (_intent(stmt_text) or _EXTENDED_MATH_CUE_RE.search(_fold(stmt_text))):
                facts = _facts(block)
            truth = _claim_truth(stmt_text, facts or {}, block=block)
            if truth is not None and truth != bool(statement.get("truth")):
                return "visual_statement_mismatch"
            decided.append(truth is not None)
        _confirm(bool(decided) and all(decided))
        return None

    stem = item.get("stem") or ""
    folded = _fold_positive_domain(stem)
    if _TRANSFORM_OR_PARAM_RE.search(folded):
        return None

    is_negated = bool(_NEGATION_RE.search(folded))
    if kind != "single_choice" and is_negated:
        return None

    if (target := _extract_fx_const_target(stem)) is not None and not is_negated:
        computed = _variation_computed(block)
        actual = count_variation_roots(computed, target) if computed is not None else None
        if actual is None:
            return None
        if kind == "short_answer":
            ans = item.get("answer") or {}
            if ans.get("kind") != "number":
                return None
            if not _close(float(ans["value_number"]), float(actual)):
                return "visual_key_mismatch"
            _confirm()
            return None
        return _choice_verdict(item, lambda text: None if (v := _number(text)) is None else _close(v, float(actual)))

    if (seg := _extract_segment_extremum_query(stem)) is not None and not is_negated:
        want, a, b = seg
        expected = _compute_segment_extremum(block, a, b, want)
        if expected is None:
            return None
        if kind == "short_answer":
            ans = item.get("answer") or {}
            if ans.get("kind") != "number":
                return None
            if not _close(float(ans["value_number"]), expected):
                return "visual_key_mismatch"
            _confirm()
            return None
        return _choice_verdict(item, lambda text: None if (v := _number(text)) is None else _close(v, expected))

    if _EXTENDED_MATH_CUE_RE.search(folded):
        return None

    intent = _intent(stem)
    claim_pos = intent is None and not is_negated and kind != "short_answer" and bool(_CLAIM_STEM_RE.search(folded))
    claim_neg = intent is None and is_negated and kind == "single_choice" and bool(_NEG_CLAIM_STEM_RE.search(folded))
    if intent is None and not claim_pos and not claim_neg:
        return None
    facts = _facts(block)
    if not facts:
        return None
    if claim_pos:
        return _choice_verdict(item, lambda text: _claim_truth(text, facts, block=block))
    if claim_neg:
        return _negated_choice_verdict(item, lambda text: _claim_truth(text, facts, block=block))
    assert intent is not None
    if kind == "short_answer":
        answer = item.get("answer") or {}
        if answer.get("kind") != "number" or intent in ("inc", "dec", "max_pt", "min_pt", "oasym"):
            return None
        return "visual_key_mismatch" if _truth(intent, float(answer["value_number"]), facts) is False else None
    reader = _reader(intent)
    if is_negated:
        return _negated_choice_verdict(item, lambda text: _truth(intent, reader(text), facts))
    return _choice_verdict(item, lambda text: _truth(intent, reader(text), facts))
