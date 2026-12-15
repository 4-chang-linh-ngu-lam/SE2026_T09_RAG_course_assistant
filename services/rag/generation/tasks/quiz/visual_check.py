"""Deterministic check of an item's answer key against its engine-built math figure.

An AI item may carry a ``variation_table`` / ``function_plot`` block computed by ``rag.visual``
from the model's own ``expr``. The model writes the key from mental arithmetic; this module
recomputes the function's features (``function_facts``) and compares them with the key, every
distractor and every true/false statement it can read. It is conservative: a question about a
transformed function (``f(x+1)``, ``g(x)``, ``|f(x)|``, ``f'(x)``), a parameter, an equation or
a negated stem, and any option it cannot parse, get no verdict instead of a guess.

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
from typing import Any

from ...grounding.safe_math import MathError, evaluate, normalize_latex_numeric

_MATH_KINDS = ("variation_table", "function_plot")
_TOL = 1e-6

# Questions whose answer is not a feature of the drawn function itself.
_OFF_FUNCTION_RE = re.compile(
    r"f\s*\(\s*(?!x\s*\))|(?<![a-z\\])[gh]\s*\(|f\s*'|f\s*\^\s*\{?\s*\\prime|f\s*\\prime|\|"
    r"|tham số|phương trình|bất phương trình|giá trị lớn nhất|giá trị nhỏ nhất|trên đoạn|nghiệm"
)
_NEGATION_RE = re.compile(r"(?<!\w)(?:sai|không|ngoại trừ|trừ)(?!\w)")
_MATH_SPAN_RE = re.compile(r"\$([^$]+)\$")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


# --------------------------------------------------------------------------- intent

def _intent(text: str) -> str | None:
    """The single feature a stem or statement asks about, or None when unclear."""
    t = _fold(text)
    found: set[str] = set()
    if "tiệm cận đứng" in t:
        found.add("vasym")
    if "tiệm cận ngang" in t:
        found.add("hasym")
    if "tiệm cận xiên" in t:
        found.add("oasym")
    if "điểm cực trị" in t and ("bao nhiêu" in t or "số điểm" in t):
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
    """Read a value out of a full sentence: its only math span, else the tail after bằng/là/tại."""
    spans = [s for s in _MATH_SPAN_RE.findall(text) if reader(s) is not None]
    if len(spans) == 1:
        return reader(spans[0])
    if spans:
        return None
    m = re.search(r"(?:bằng|là|tại|trên)\s+(.+)$", unicodedata.normalize("NFC", text).strip())
    return reader(m.group(1)) if m else None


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


def figure_lines(item: dict) -> list[str]:
    """What the student reads off the item's figure, as text for the solver; [] when none."""
    lines: list[str] = []
    for block in item.get("blocks") or []:
        if not isinstance(block, dict) or block.get("placement", "stem") != "stem":
            continue
        if block.get("kind") in _MATH_KINDS and isinstance(block.get("spec"), dict):
            facts = _facts(block)
            if facts is None:
                continue
            from ....visual import describe_function_facts

            if block["kind"] == "function_plot":
                label = "Đồ thị của hàm số y = f(x)"
            elif list(block["spec"].get("rows") or []) == ["sign"]:
                label = "Bảng xét dấu đạo hàm f'(x)"
            else:
                label = "Bảng biến thiên của hàm số y = f(x)"
            lines.append(f"{label} cho thấy:")
            lines.extend(describe_function_facts(facts))
        elif block.get("kind") == "chem_structure":
            computed = block.get("computed") or {}
            spec = block.get("spec") or {}
            smiles = spec.get("smiles") or ""
            formula = computed.get("formula") or ""
            if smiles or formula:
                lines.append(
                    "Hình vẽ công thức cấu tạo của một chất"
                    + (f" (SMILES {smiles})" if smiles else "")
                    + (f", công thức phân tử {formula}" if formula else "")
                    + "."
                )
    return lines


_CLAIM_STEM_RE = re.compile(r"(?:mệnh đề|khẳng định|phát biểu)[^?.]*đúng")


def _claim_truth(text: str, facts: dict[str, Any]) -> bool | None:
    """Truth of one self-contained claim (an option or a statement), None when unreadable."""
    folded = _fold(text)
    if _NEGATION_RE.search(folded) or _OFF_FUNCTION_RE.search(folded):
        return None
    intent = _intent(text)
    if intent is None or not facts:
        return None
    return _truth(intent, _statement_value(text, _reader(intent)), facts)


def _choice_keys(item: dict) -> list[str]:
    return [item["correct_answer"]] if item["type"] == "single_choice" else list(item.get("correct_answers") or [])


def _choice_verdict(item: dict, truth: Callable[[str], bool | None]) -> str | None:
    if any(truth(k) is False for k in _choice_keys(item)):
        return "visual_key_mismatch"
    if any(truth(d["text"]) is True for d in item.get("distractors") or []):
        return "visual_distractor_true"
    return None


def check_visual_answer(item: dict) -> str | None:
    """A reject code when the key/options/statements contradict the item's math figure."""
    block = math_visual(item)
    kind = item.get("type")
    if block is None or kind not in ("single_choice", "multiple_choice", "short_answer", "true_false_4"):
        return None

    if kind == "true_false_4":
        if _OFF_FUNCTION_RE.search(_fold(item.get("context") or "")):
            return None
        statements = [s for s in item.get("statements") or [] if _intent(s.get("text") or "")]
        facts = _facts(block) if statements else None
        if not facts:
            return None
        for statement in statements:
            truth = _claim_truth(statement["text"], facts)
            if truth is not None and truth != bool(statement.get("truth")):
                return "visual_statement_mismatch"
        return None

    stem = item.get("stem") or ""
    folded = _fold(stem)
    if _NEGATION_RE.search(folded) or _OFF_FUNCTION_RE.search(folded):
        return None
    intent = _intent(stem)
    claim_options = intent is None and kind != "short_answer" and bool(_CLAIM_STEM_RE.search(folded))
    if intent is None and not claim_options:
        return None
    facts = _facts(block)
    if not facts:
        return None
    if claim_options:
        # "Mệnh đề nào dưới đây đúng?": every option is a claim about the figure.
        return _choice_verdict(item, lambda text: _claim_truth(text, facts))
    assert intent is not None
    if kind == "short_answer":
        answer = item.get("answer") or {}
        if answer.get("kind") != "number" or intent in ("inc", "dec", "max_pt", "min_pt", "oasym"):
            return None
        return "visual_key_mismatch" if _truth(intent, float(answer["value_number"]), facts) is False else None
    reader = _reader(intent)
    return _choice_verdict(item, lambda text: _truth(intent, reader(text), facts))
