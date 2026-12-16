"""Dual-Target Visual Block v1 -> XeLaTeX snippets (``tkz-tab``, ``pgfplots``, plain ``tikz``).

Only ``computed`` is ever drawn, and only after the block passes
``validate_visual_block(..., require_spec=False)`` again here: this module does not trust that
the caller (or the stored snapshot) validated it. Every number is printed from a finite float
with a fixed format and every label is rebuilt from a strict allowlist; no free text from the
block reaches the TeX source, and no ``expression`` / ``gnuplot`` / ``\\input`` style primitive
is ever emitted.

``render_visual_block`` never raises: a block that cannot be drawn safely becomes its
sanitized ``alt`` text, so one bad figure cannot fail the whole exam PDF.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from app.modules.exam_export.latex_sanitizer import LatexSanitizationError, sanitize_plain_text
from app.modules.exam_export.visual_contract import (
    _ALLOWED_ELEMENTS,
    validate_visual_block,
)

FALLBACK_ALT = "[Hình minh họa không hiển thị được]"

_COORD_BOUND = 10_000.0
_MAX_LABEL_CHARS = 64
_LABEL_COMMANDS = frozenset({"infty", "pm", "mp", "frac", "dfrac", "tfrac", "sqrt", "pi", "ln"})
_COMMAND_ARITY = {"frac": 2, "dfrac": 2, "tfrac": 2, "sqrt": 1}
_COMMAND_RE = re.compile(r"\\([A-Za-z]+)")
_LABEL_CHARS_RE = re.compile(r"[A-Za-z0-9 .+\-=<>'()^_{}\\]*")
_POINT_LABEL_CHARS_RE = re.compile(r"[A-Za-z0-9 .,;+\-=<>'()^_{}\\]*")
_POS_RANK = {"bottom": 0, "mid": 1, "top": 2}
_DMARK_TKZ = {"": "t", "0": "z", "d": "d"}


class VisualTexError(ValueError):
    """A visual block cannot be turned into safe TeX."""


@dataclass(frozen=True)
class RenderedVisual:
    tex: str
    fallback: bool = False


# --------------------------------------------------------------------------- primitives


def _num(value: object, *, bound: float = _COORD_BOUND) -> str:
    """Fixed ``:.4f`` number; NaN/Inf/bool/out-of-range values are refused."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VisualTexError("number_expected")
    number = float(value)
    if not math.isfinite(number) or abs(number) > bound:
        raise VisualTexError("number_out_of_range")
    text = f"{number:.4f}"
    return "0.0000" if text == "-0.0000" else text


def _group_end(text: str, start: int) -> int:
    depth = 0
    for idx in range(start, len(text)):
        if text[idx] == "{":
            depth += 1
        elif text[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise VisualTexError("label_unbalanced")


def _check_math(text: str) -> None:
    """Allowlisted commands only, with their required ``{}`` arguments, balanced groups."""
    idx, size = 0, len(text)
    while idx < size:
        char = text[idx]
        if char == "\\":
            match = _COMMAND_RE.match(text, idx)
            if match is None or match.group(1) not in _LABEL_COMMANDS:
                raise VisualTexError("label_command")
            idx = match.end()
            for _ in range(_COMMAND_ARITY.get(match.group(1), 0)):
                while idx < size and text[idx] == " ":
                    idx += 1
                if idx >= size or text[idx] != "{":
                    raise VisualTexError("label_argument")
                end = _group_end(text, idx)
                _check_math(text[idx + 1 : end])
                idx = end + 1
            continue
        if char == "{":
            end = _group_end(text, idx)
            _check_math(text[idx + 1 : end])
            idx = end + 1
            continue
        if char == "}":
            raise VisualTexError("label_unbalanced")
        if char in "^_":
            nxt = text[idx + 1] if idx + 1 < size else ""
            if not (nxt in {"{", "\\"} or nxt.isascii() and nxt.isalnum()):
                raise VisualTexError("label_script")
        idx += 1


def _label(value: object, *, punctuation: bool = False) -> str:
    """A math label that is safe inside ``$...$`` and inside a tkz/pgf argument list."""
    if not isinstance(value, str):
        raise VisualTexError("label_text_expected")
    text = value.strip()
    pattern = _POINT_LABEL_CHARS_RE if punctuation else _LABEL_CHARS_RE
    if not text or len(text) > _MAX_LABEL_CHARS or not pattern.fullmatch(text) or "^^" in text:
        raise VisualTexError("label_invalid")
    _check_math(text)
    return text


# --------------------------------------------------------------------------- variation_table


def _pos_sign(pos: object) -> str:
    if pos == "top":
        return "+"
    if pos == "bottom":
        return "-"
    raise VisualTexError("jump_position")


def _side_rank(entry: dict[str, Any], side: str) -> int:
    """Vertical rank of the curve just ``left``/``right`` of column ``entry``."""
    if entry["kind"] == "jump":
        return _POS_RANK[entry[side]["pos"]]
    return _POS_RANK[entry["pos"]]


# Row labels per ``computed.fn`` (fixed strings, never taken from the payload).
_FN_LABELS = {"y": ("y'", "y"), "f": ("f'(x)", "f(x)"), "g": ("g'(x)", "g(x)")}


def _variation_tex(computed: dict[str, Any]) -> str:
    xs, d_marks = computed["xs"], computed["d_marks"]
    signs, arrows, ys = computed["signs"], computed["arrows"], computed["ys"]
    sign_only = computed.get("rows") == ["sign"]
    fn = computed.get("fn", "y")
    if fn not in _FN_LABELS:
        raise VisualTexError("variation_fn")
    n = len(xs)
    if not 2 <= n <= 9 or not (
        len(d_marks) == n and len(ys) == (0 if sign_only else n) and len(signs) == len(arrows) == n - 1
    ):
        raise VisualTexError("variation_length")

    line: list[str] = []
    for idx in range(n):
        mark = _DMARK_TKZ.get(d_marks[idx])
        if mark is None:
            raise VisualTexError("variation_dmark")
        line.append("" if mark == "t" and idx in (0, n - 1) else mark)
        if idx < n - 1:
            if signs[idx] not in {"+", "-"} or arrows[idx] != ("up" if signs[idx] == "+" else "down"):
                raise VisualTexError("variation_sign_arrow")
            line.append(signs[idx])

    variation: list[str] = []
    ima_lines: list[str] = []
    for idx, entry in enumerate(ys):
        if entry["kind"] == "jump":
            if not 0 < idx < n - 1:
                raise VisualTexError("jump_at_border")
            left, right = entry["left"], entry["right"]
            variation.append(
                f"{_pos_sign(left['pos'])}D{_pos_sign(right['pos'])}"
                f"/${_label(left['v'])}$/${_label(right['v'])}$"
            )
        elif entry["pos"] == "mid":
            if idx == 0 or idx == n - 1:
                raise VisualTexError("variation_mid_border")
            variation.append("R/")
            left_i = next(
                (j for j in range(idx - 1, -1, -1) if ys[j]["kind"] == "jump" or ys[j]["pos"] != "mid"),
                None,
            )
            right_i = next(
                (j for j in range(idx + 1, n) if ys[j]["kind"] == "jump" or ys[j]["pos"] != "mid"),
                None,
            )
            if left_i is None or right_i is None:
                raise VisualTexError("variation_mid_bounds")
            ima_lines.append(rf"\tkzTabIma{{{left_i + 1}}}{{{right_i + 1}}}{{{idx + 1}}}{{${_label(entry['v'])}$}}")
        else:
            variation.append(f"{_pos_sign(entry['pos'])}/${_label(entry['v'])}$")

    for idx, arrow in enumerate([] if sign_only else arrows):
        start, end = _side_rank(ys[idx], "right"), _side_rank(ys[idx + 1], "left")
        if 1 in (start, end):
            continue
        if (arrow == "up" and start >= end) or (arrow == "down" and start <= end):
            raise VisualTexError("variation_arrow_position")

    columns = ",".join(f"${_label(x['tex'])}$" for x in xs)
    spacing = f"{min(2.4, 14.0 / (n - 1)):.2f}"
    deriv, func = _FN_LABELS[fn]
    rows = f"$x$/1,${deriv}$/1" if sign_only else f"$x$/1,${deriv}$/1,${func}$/2"
    body = [
        r"\begin{tikzpicture}",
        rf"\tkzTabInit[lgt=1.20,espcl={spacing}]{{{rows}}}{{{columns}}}",
        rf"\tkzTabLine{{{','.join(line)}}}",
    ]
    if not sign_only:
        body.append(rf"\tkzTabVar{{{','.join(variation)}}}")
        body.extend(ima_lines)
    body.append(r"\end{tikzpicture}")
    return "\n".join(body)


# --------------------------------------------------------------------------- function_plot


def _clip_oblique(
    slope: float, intercept: float, win: tuple[float, float, float, float]
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    x0, x1, y0, y1 = win
    if slope == 0.0:
        return ((x0, intercept), (x1, intercept)) if y0 <= intercept <= y1 else None
    xa, xb = sorted(((y0 - intercept) / slope, (y1 - intercept) / slope))
    lo, hi = max(x0, xa), min(x1, xb)
    if lo >= hi:
        return None
    return (lo, slope * lo + intercept), (hi, slope * hi + intercept)


def _ticks(values: list[Any]) -> str:
    shown = [_num(v) for v in values if float(v) != 0.0]
    return "{" + ",".join(shown) + "}" if shown else r"\empty"


def _plot_tex(computed: dict[str, Any]) -> str:
    window = computed["window"]
    x0, x1, y0, y1 = (float(window[k]) for k in ("x0", "x1", "y0", "y1"))
    axis = computed["axis_labels"]
    options = [
        "axis lines=middle",
        f"xmin={_num(x0)}",
        f"xmax={_num(x1)}",
        f"ymin={_num(y0)}",
        f"ymax={_num(y1)}",
        "width=7.5cm",
        "height=6.0cm",
        "enlargelimits=false",
        f"xlabel={{${_label(axis['x'])}$}}",
        f"ylabel={{${_label(axis['y'])}$}}",
        "xlabel style={at={(current axis.right of origin)},anchor=west}",
        "ylabel style={at={(current axis.above origin)},anchor=south}",
        r"ticklabel style={font=\scriptsize}",
        f"xtick={_ticks(computed['ticks']['x'])}",
        f"ytick={_ticks(computed['ticks']['y'])}",
    ]
    lines = [r"\begin{tikzpicture}", r"\begin{axis}[" + ",".join(options) + "]"]

    for segment in computed["segments"]:
        coords = " ".join(f"({_num(px)},{_num(py)})" for px, py in segment)
        lines.append(rf"\addplot[thick] coordinates {{{coords}}};")

    def inside(px: float, py: float) -> bool:
        return x0 <= px <= x1 and y0 <= py <= y1

    for asym in computed["asymptotes"]:
        if asym["type"] == "v" and x0 <= asym["x"] <= x1:
            ax = _num(asym["x"])
            lines.append(rf"\draw[dashed] (axis cs:{ax},{_num(y0)}) -- (axis cs:{ax},{_num(y1)});")
        elif asym["type"] == "h" and y0 <= asym["y"] <= y1:
            ay = _num(asym["y"])
            lines.append(rf"\draw[dashed] (axis cs:{_num(x0)},{ay}) -- (axis cs:{_num(x1)},{ay});")
        elif asym["type"] == "oblique":
            ends = _clip_oblique(float(asym["slope"]), float(asym["intercept"]), (x0, x1, y0, y1))
            if ends is not None:
                (ax0, ay0), (ax1, ay1) = ends
                lines.append(
                    rf"\draw[dashed] (axis cs:{_num(ax0)},{_num(ay0)}) -- "
                    rf"(axis cs:{_num(ax1)},{_num(ay1)});"
                )

    base_x, base_y = min(max(0.0, x0), x1), min(max(0.0, y0), y1)
    for point in computed["points"]:
        px, py = float(point["x"]), float(point["y"])
        if not inside(px, py):
            continue
        cx, cy = _num(px), _num(py)
        lines.append(rf"\addplot[only marks,mark=*,mark size=1.5pt] coordinates {{({cx},{cy})}};")
        if point["guides"]:
            lines.append(rf"\draw[dotted] (axis cs:{cx},{_num(base_y)}) -- (axis cs:{cx},{cy});")
            lines.append(rf"\draw[dotted] (axis cs:{_num(base_x)},{cy}) -- (axis cs:{cx},{cy});")
        if point["label"]:
            text = _label(point["label"], punctuation=True)
            lines.append(rf"\node[above right,font=\scriptsize] at (axis cs:{cx},{cy}) {{${text}$}};")
    if inside(0.0, 0.0):
        lines.append(
            rf"\node[below left,font=\scriptsize] at (axis cs:0.0000,0.0000) {{${_label(axis['origin'])}$}};"
        )
    lines += [r"\end{axis}", r"\end{tikzpicture}"]
    return "\n".join(lines)


# --------------------------------------------------------------------------- chem_structure


def _atom_label(atom: dict[str, Any], style: str, *, is_isolated: bool = False) -> str:
    element, hydrogens, charge = atom["el"], atom["h"], atom["charge"]
    if element not in _ALLOWED_ELEMENTS or not 0 <= hydrogens <= 4 or not -3 <= charge <= 3:
        raise VisualTexError("atom_not_allowed")
    if element == "C" and charge == 0 and style == "skeletal" and not is_isolated:
        return ""
    text = r"\mathrm{" + element + ("H" if hydrogens else "") + "}"
    if hydrogens > 1:
        text += "_{" + str(hydrogens) + "}"
    if charge:
        text += "^{" + (str(abs(charge)) if abs(charge) > 1 else "") + ("+" if charge > 0 else "-") + "}"
    return text


def _chem_tex(computed: dict[str, Any]) -> str:
    atoms, bonds = computed["atoms"], computed["bonds"]
    view_x, view_y, view_w, view_h = (float(v) for v in computed["viewBox"])
    by_id = {atom["id"]: atom for atom in atoms}
    degree_by_id: dict[int, int] = {}
    for bond in bonds:
        degree_by_id[bond["a"]] = degree_by_id.get(bond["a"], 0) + 1
        degree_by_id[bond["b"]] = degree_by_id.get(bond["b"], 0) + 1
    longest = max(
        (
            math.hypot(by_id[b["a"]]["x"] - by_id[b["b"]]["x"], by_id[b["a"]]["y"] - by_id[b["b"]]["y"])
            for b in bonds
        ),
        default=0.0,
    )
    scale = min(6.0 / view_w, 4.5 / view_h, 1.5 / longest if longest > 0 else math.inf)

    def place(atom: dict[str, Any]) -> tuple[float, float]:
        return (float(atom["x"]) - view_x) * scale, (view_y + view_h - float(atom["y"])) * scale

    lines = [r"\begin{tikzpicture}[line width=0.6pt]"]
    for bond in bonds:
        (ax, ay), (bx, by) = place(by_id[bond["a"]]), place(by_id[bond["b"]])
        length = math.hypot(bx - ax, by - ay)
        if length < 1e-6:
            raise VisualTexError("bond_zero_length")
        nx, ny = -(by - ay) / length, (bx - ax) / length
        order = bond["order"]
        offsets = {1: (0.0,), 2: (-0.05, 0.05), 3: (-0.09, 0.0, 0.09)}.get(order)
        if offsets is None:
            raise VisualTexError("bond_order")
        for off in offsets:
            lines.append(_segment(ax + nx * off, ay + ny * off, bx + nx * off, by + ny * off))
        if bond["aromatic"] and order == 1:
            lines.append(_segment(ax + nx * 0.11, ay + ny * 0.11, bx + nx * 0.11, by + ny * 0.11, True))
    for atom in atoms:
        is_isolated = degree_by_id.get(atom["id"], 0) == 0
        label = _atom_label(atom, computed["style"], is_isolated=is_isolated)
        if label:
            x, y = place(atom)
            lines.append(rf"\node[fill=white,inner sep=1pt] at ({_num(x)},{_num(y)}) {{${label}$}};")
    lines.append(r"\end{tikzpicture}")
    return "\n".join(lines)


def _segment(ax: float, ay: float, bx: float, by: float, dashed: bool = False) -> str:
    style = "[dashed]" if dashed else ""
    return rf"\draw{style} ({_num(ax)},{_num(ay)}) -- ({_num(bx)},{_num(by)});"


# --------------------------------------------------------------------------- public API

_BUILDERS = {
    "variation_table": _variation_tex,
    "function_plot": _plot_tex,
    "chem_structure": _chem_tex,
}


def visual_block_tex(block: object) -> str:
    """TeX for one visual block (``tikzpicture`` only); raises ``VisualTexError`` if unsafe."""
    try:
        clean = validate_visual_block(block, require_spec=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise VisualTexError("invalid_visual_block") from exc
    try:
        return _BUILDERS[clean["kind"]](clean["computed"])
    except VisualTexError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError) as exc:
        raise VisualTexError("visual_shape") from exc


def visual_fallback_tex(block: object) -> str:
    """The block's ``alt`` text, sanitized (never raises, never empty)."""
    alt = block.get("alt") if isinstance(block, dict) else None
    for candidate in (alt[:400] if isinstance(alt, str) else "", FALLBACK_ALT):
        try:
            text = sanitize_plain_text(candidate, field="visual.alt")
        except LatexSanitizationError:
            continue
        if text:
            return text
    return sanitize_plain_text(FALLBACK_ALT)


def render_visual_block(block: object) -> RenderedVisual:
    """Fail closed: any problem with this block yields its sanitized ``alt`` instead."""
    try:
        return RenderedVisual(visual_block_tex(block))
    except (
        VisualTexError,
        LatexSanitizationError,
        ValueError,
        TypeError,
        ArithmeticError,
        KeyError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        return RenderedVisual(visual_fallback_tex(block), fallback=True)


def render_visual_block_tex(block: object) -> str:
    return render_visual_block(block).tex
