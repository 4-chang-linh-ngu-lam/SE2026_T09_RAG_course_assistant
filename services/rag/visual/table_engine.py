"""Teacher-declared variation / sign tables (``variation_table`` with ``spec.manual``).

THPT questions usually show the table of an abstract ``y = f(x)`` whose values the author
chooses ("Cho hàm số y = f(x) có bảng biến thiên như sau"), not one computed from a formula.
This engine takes the declared columns and refuses a table that cannot belong to any function:
x values must increase, an arrow must go up exactly on a ``+`` interval and reach a larger value,
a ``0`` / blank column needs a finite value, a ``d`` (undefined) column needs two one-sided
values, and a blank interior column cannot change the sign. Positions (top / bottom / mid) are
derived, never typed. Pure stdlib: no SymPy.

``spec.manual``::

    {"xs": ["-inf", "-1", "1", "+inf"], "signs": ["+", "-", "+"],
     "marks": ["", "0", "0", ""], "ys": ["-inf", "3", "-1", "+inf"]}

``ys[i]`` is ``{"left": .., "right": ..}`` on a ``d`` column; ``rows: ["sign"]`` (bảng xét dấu
f'(x)) has no ``ys``. Values are integers, decimals, ``a/b`` or ``±inf``.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from .contract import (
    VARIATION_ROWS,
    VISUAL_ENGINE_NAME,
    VISUAL_ENGINE_VERSION,
    VISUAL_SCHEMA_VERSION,
    VisualContractError,
    compute_spec_hash,
    validate_visual_block,
)

_INF = math.inf
Value = Fraction | float  # float only for ±inf


def parse_exact(raw: object, field: str) -> tuple[Value, str]:
    """``(value, canonical text)`` of one declared value."""
    if not isinstance(raw, str):
        raise VisualContractError(f"invalid_manual_value:{field}")
    text = raw.strip().replace("−", "-").replace(",", ".")
    if text in ("inf", "+inf", "+oo", "oo"):
        return _INF, "+inf"
    if text in ("-inf", "-oo"):
        return -_INF, "-inf"
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise VisualContractError(f"invalid_manual_value:{field}") from None
    if abs(value) > 10**6 or value.denominator > 1000:
        raise VisualContractError(f"invalid_manual_value:{field}")
    if "." in text and value.denominator != 1:
        canonical = format(float(value), ".6g")
    elif value.denominator == 1:
        canonical = str(value.numerator)
    else:
        canonical = f"{value.numerator}/{value.denominator}"
    return value, canonical


def value_tex(value: Value, canonical: str) -> str:
    if value == _INF:
        return r"+\infty"
    if value == -_INF:
        return r"-\infty"
    assert isinstance(value, Fraction)
    if value.denominator == 1 or "." in canonical:
        return canonical
    sign = "-" if value < 0 else ""
    return rf"{sign}\frac{{{abs(value.numerator)}}}{{{value.denominator}}}"


def _less(a: Value, b: Value) -> bool:
    return float(a) < float(b) if isinstance(a, float) or isinstance(b, float) else a < b


def _read_table(spec: dict[str, Any]) -> dict[str, Any]:
    """Parse and check a declared table; returns parsed columns or raises a reason code."""
    manual = spec.get("manual")
    if not isinstance(manual, dict):
        raise VisualContractError("invalid_manual_table")
    rows = tuple(spec.get("rows") or VARIATION_ROWS[0])
    if rows not in VARIATION_ROWS:
        raise VisualContractError("invalid_variation_rows")
    sign_only = rows == ("sign",)
    xs_raw, signs, marks = manual.get("xs"), manual.get("signs"), manual.get("marks")
    if not isinstance(xs_raw, list) or not 2 <= len(xs_raw) <= 9:
        raise VisualContractError("invalid_manual_xs")
    n = len(xs_raw)
    if not isinstance(signs, list) or len(signs) != n - 1 or any(s not in ("+", "-") for s in signs):
        raise VisualContractError("invalid_manual_signs")
    if not isinstance(marks, list) or len(marks) != n or any(m not in ("", "0", "d") for m in marks):
        raise VisualContractError("invalid_manual_marks")

    xs = [parse_exact(x, f"xs[{i}]") for i, x in enumerate(xs_raw)]
    for i, (value, _) in enumerate(xs):
        if value == -_INF and i != 0 or value == _INF and i != n - 1:
            raise VisualContractError("manual_infinity_inside")
    if any(not _less(xs[i][0], xs[i + 1][0]) for i in range(n - 1)):
        raise VisualContractError("manual_xs_not_increasing")
    if marks[0] or marks[-1]:
        raise VisualContractError("manual_mark_at_border")
    for i in range(1, n - 1):
        if marks[i] == "" and signs[i - 1] != signs[i]:
            raise VisualContractError(f"manual_sign_change_without_mark:{i}")

    if sign_only:
        if manual.get("ys") not in (None, []):
            raise VisualContractError("manual_sign_table_has_values")
        return {"xs": xs, "signs": signs, "marks": marks, "ys": None, "rows": rows}

    ys_raw = manual.get("ys")
    if not isinstance(ys_raw, list) or len(ys_raw) != n:
        raise VisualContractError("invalid_manual_ys")
    ys: list[Any] = []
    for i, y in enumerate(ys_raw):
        if marks[i] == "d":
            if not isinstance(y, dict) or set(y) != {"left", "right"}:
                raise VisualContractError(f"invalid_manual_jump:{i}")
            ys.append({"left": parse_exact(y["left"], f"ys[{i}].left"),
                       "right": parse_exact(y["right"], f"ys[{i}].right")})
            continue
        if isinstance(y, dict):
            raise VisualContractError(f"invalid_manual_jump:{i}")
        parsed = parse_exact(y, f"ys[{i}]")
        x_value = xs[i][0]
        if math.isinf(float(parsed[0])) and not math.isinf(float(x_value)):
            # A finite x with an infinite value is a vertical asymptote: mark the column "d".
            raise VisualContractError(f"manual_infinite_value_needs_d:{i}")
        ys.append(parsed)

    def right_of(i: int) -> Value:
        return ys[i]["right"][0] if marks[i] == "d" else ys[i][0]

    def left_of(i: int) -> Value:
        return ys[i]["left"][0] if marks[i] == "d" else ys[i][0]

    for i, sign in enumerate(signs):
        start, end = right_of(i), left_of(i + 1)
        if sign == "+" and not _less(start, end) or sign == "-" and not _less(end, start):
            raise VisualContractError(f"manual_arrow_value_conflict:{i}")
    return {"xs": xs, "signs": signs, "marks": marks, "ys": ys, "rows": rows}


def _computed(table: dict[str, Any], fn: str) -> dict[str, Any]:
    xs, signs, marks, ys = table["xs"], table["signs"], table["marks"], table["ys"]
    n = len(xs)
    arrows = ["up" if s == "+" else "down" for s in signs]
    computed: dict[str, Any] = {
        "xs": [{"tex": value_tex(v, c), "exact": c} for v, c in xs],
        "d_marks": list(marks),
        "signs": list(signs),
        "arrows": arrows,
        "ys": [],
    }
    if ys is not None:
        for i in range(n):
            arr_l = arrows[i - 1] if i > 0 else None
            arr_r = arrows[i] if i < n - 1 else None
            if marks[i] == "d":
                (lv, lc), (rv, rc) = ys[i]["left"], ys[i]["right"]
                computed["ys"].append({
                    "kind": "jump",
                    "left": {"v": value_tex(lv, lc), "pos": "top" if arr_l == "up" else "bottom"},
                    "right": {"v": value_tex(rv, rc), "pos": "bottom" if arr_r == "up" else "top"},
                })
                continue
            value, canonical = ys[i]
            if arr_l is None:
                pos = "bottom" if arr_r == "up" else "top"
            elif arr_r is None:
                pos = "top" if arr_l == "up" else "bottom"
            elif arr_l == "up" and arr_r == "down":
                pos = "top"
            elif arr_l == "down" and arr_r == "up":
                pos = "bottom"
            else:
                pos = "mid"
            kind = "inf" if math.isinf(float(value)) else "value"
            computed["ys"].append({"kind": kind, "v": value_tex(value, canonical), "pos": pos})
    if fn != "y":
        computed["fn"] = fn
    if table["rows"] == ("sign",):
        computed["rows"] = ["sign"]
    return computed


def build_manual_variation_table_block(
    spec: dict[str, Any],
    *,
    block_id: str = "blk_var_1",
    caption: str = "",
    origin: str = "teacher",
    placement: str = "stem",
    alt: str = "",
) -> dict[str, Any]:
    """A validated ``variation_table`` block from a declared (manual) table."""
    fn = spec.get("fn", "f")
    if fn not in ("y", "f", "g"):
        raise VisualContractError("invalid_variation_fn")
    table = _read_table(spec)
    clean_manual: dict[str, Any] = {
        "xs": [c for _, c in table["xs"]],
        "signs": list(table["signs"]),
        "marks": list(table["marks"]),
    }
    if table["ys"] is not None:
        clean_manual["ys"] = [
            {"left": y["left"][1], "right": y["right"][1]} if isinstance(y, dict) else y[1]
            for y in table["ys"]
        ]
    clean_spec = {"manual": clean_manual, "fn": fn, "rows": list(table["rows"])}
    sign_only = table["rows"] == ("sign",)
    default_alt = "Bảng xét dấu của đạo hàm." if sign_only else "Bảng biến thiên của hàm số."
    block = {
        "id": block_id,
        "kind": "variation_table",
        "schema_version": VISUAL_SCHEMA_VERSION,
        "origin": origin,
        "placement": placement,
        "spec": clean_spec,
        "computed": _computed(table, fn),
        "engine": {"name": VISUAL_ENGINE_NAME, "version": VISUAL_ENGINE_VERSION},
        "spec_hash": compute_spec_hash("variation_table", clean_spec),
        "caption": caption,
        "alt": alt.strip() or default_alt,
    }
    return validate_visual_block(block, require_spec=True)


def table_facts(spec: dict[str, Any]) -> dict[str, Any]:
    """``function_facts``-shaped features of a declared table (for answer checking).

    Unknown features are ``None`` rather than guessed: a sign table has no values, and in a
    sign table a ``d`` column may or may not be a point of the domain, so its extrema and the
    intervals crossing it are unknown (``breaks``).
    """
    table = _read_table(spec)
    xs, signs, marks, ys = table["xs"], table["signs"], table["marks"], table["ys"]
    n = len(xs)
    sign_only = ys is None
    num = [float(v) for v, _ in xs]
    tex = [value_tex(v, c) for v, c in xs]

    def interval_tex(i: int, j: int) -> str:
        return f"({tex[i]}; {tex[j]})"

    runs: list[list[int]] = []
    for i in range(n - 1):
        if runs and signs[runs[-1][2]] == signs[i] and marks[i] != "d":
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, i])
    increasing, decreasing = [], []
    for start, end, sidx in runs:
        entry = {"a": num[start], "b": num[end], "tex": interval_tex(start, end)}
        (increasing if signs[sidx] == "+" else decreasing).append(entry)

    extrema_known = not (sign_only and "d" in marks)
    maxima: list[dict[str, Any]] = []
    minima: list[dict[str, Any]] = []
    for i in range(1, n - 1):
        if marks[i] == "d" or signs[i - 1] == signs[i]:
            continue
        y_val = None if ys is None else float(ys[i][0])
        y_tex = None if ys is None else value_tex(*ys[i])
        point = {"x": num[i], "y": y_val, "x_tex": tex[i], "y_tex": y_tex}
        (maxima if signs[i - 1] == "+" else minima).append(point)

    vertical, horizontal = [], []
    if ys is not None:
        for i in range(n):
            if marks[i] == "d" and any(math.isinf(float(ys[i][side][0])) for side in ("left", "right")):
                vertical.append(num[i])
        for i in (0, n - 1):
            if math.isinf(num[i]) and not math.isinf(float(ys[i][0])):
                horizontal.append(float(ys[i][0]))
    y_intercept = None
    if ys is not None and 0.0 in num and marks[num.index(0.0)] != "d":
        y_intercept = float(ys[num.index(0.0)][0])
    return {
        "class": "manual",
        "sign_only": sign_only,
        "increasing": increasing,
        "decreasing": decreasing,
        "maxima": maxima if extrema_known else None,
        "minima": minima if extrema_known else None,
        "breaks": [num[i] for i in range(n) if marks[i] == "d"] if sign_only else [],
        # Asymptotes are only read off a full table; a sign table says nothing about them.
        "vertical_asymptotes": None if sign_only else vertical,
        "horizontal_asymptotes": None if sign_only else sorted(set(horizontal)),
        "oblique_asymptotes": None if sign_only else [],
        "y_intercept": y_intercept,
    }
