"""Shared pure-stdlib Dual-Target Visual Block v1 contract.

This module MUST stay byte-identical between:
- ``services/rag/visual/contract.py``
- ``services/learning/app/modules/exam_export/visual_contract.py``

No third-party imports (no sympy, rdkit, pydantic, fastapi) are permitted here so
every service validates and hashes visual blocks identically.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Collection, Mapping
from typing import Any

VISUAL_SCHEMA_VERSION = 1
VISUAL_ENGINE_NAME = "lumi-visual"
VISUAL_ENGINE_VERSION = "1.1.0"
VISUAL_KINDS = ("variation_table", "function_plot", "chem_structure")
VISUAL_PLACEMENTS = ("stem", "option", "solution")
VISUAL_ORIGINS = ("ai_spec", "teacher", "teacher_manual")

MAX_CAPTION_CHARS = 300
MAX_ALT_CHARS = 400
MAX_ID_CHARS = 64
MAX_EXPR_CHARS = 120
MAX_VARIATION_COLS = 9
MAX_PLOT_SEGMENTS = 8
MAX_PLOT_TOTAL_POINTS = 400
MAX_PLOT_ASYMPTOTES = 4
MAX_PLOT_POINTS = 12
MAX_PLOT_TICKS = 15
MAX_PLOT_COORD = 1000.0
MAX_VIEW_X = 50.0
MAX_VIEW_Y = 500.0
PLOT_VIEW_FLAGS = ("asymptotes", "key_points", "guides")
VARIATION_FUNCTION_NAMES = ("y", "f", "g")
VARIATION_ROWS = (("sign", "variation"), ("sign",))
MAX_MANUAL_VALUE_CHARS = 24
MAX_CHEM_ATOMS = 40
MAX_CHEM_BONDS = 60
MAX_CHEM_SMILES_CHARS = 120

_SPEC_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_EXACT_VALUE_RE = re.compile(r"^[+-]?(?:\d+(?:/\d+)?|\d+(?:\.\d+)?|inf)$")
_EXPR_ASCII_RE = re.compile(r"^[0-9x+\-*/^().\s]{1,120}$")
_TEX_CMD_RE = re.compile(r"\\([A-Za-z]+)")
_ALLOWED_LABEL_TEX_CMDS = frozenset({"infty", "pm", "mp", "frac", "dfrac", "tfrac", "sqrt", "pi", "ln"})
_FORBIDDEN_RAW_CHARS = frozenset({"$", "%", ";", "#", "&", "~", ",", "/", "\n", "\r", "\t"})
_FUNCTION_CLASSES = frozenset({"poly3", "poly4_even", "rat_11", "rat_21"})
_CHEM_STYLES = frozenset({"condensed_2d", "expanded", "skeletal"})
_ALLOWED_ELEMENTS = frozenset(
    {
        "H",
        "C",
        "N",
        "O",
        "F",
        "P",
        "S",
        "Cl",
        "Br",
        "I",
        "Na",
        "K",
        "Ca",
        "Mg",
        "Al",
        "Fe",
        "Cu",
        "Zn",
        "Ag",
        "Si",
    }
)
_FORMULA_RE = re.compile(r"^[A-Za-z0-9()+\-\s]{1,64}$")
_LABEL_TEXT_RE = re.compile(r"^[A-Za-z0-9_.,;+\-\s\\{}()^]{1,40}$")


class VisualContractError(ValueError):
    """Raised when a Dual-Target Visual Block v1 payload fails schema or safety validation."""


def canonical_json(payload: Any) -> str:
    """Deterministic UTF-8 canonical JSON rejecting NaN/Inf values."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def compute_spec_hash(
    kind: str,
    spec: Mapping[str, Any],
    *,
    schema_version: int = VISUAL_SCHEMA_VERSION,
    engine_version: str = VISUAL_ENGINE_VERSION,
) -> str:
    """Deterministic SHA-256 commitment binding ``spec``, ``kind``, and engine version."""
    envelope = {
        "kind": str(kind),
        "schema_version": int(schema_version),
        "engine_version": str(engine_version),
        "spec": dict(spec),
    }
    digest = hashlib.sha256(canonical_json(envelope).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _finite_float(val: object, *, name: str = "number", bound: float = MAX_PLOT_COORD) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise VisualContractError(f"invalid_float:{name}")
    fval = float(val)
    if not math.isfinite(fval) or abs(fval) > bound:
        raise VisualContractError(f"out_of_bounds_float:{name}")
    return fval


def _clean_text_field(val: object, *, max_len: int, field: str) -> str:
    if val is None:
        return ""
    if not isinstance(val, str):
        raise VisualContractError(f"invalid_str:{field}")
    text = unicodedata.normalize("NFC", val).strip()
    if len(text) > max_len:
        raise VisualContractError(f"too_long:{field}")
    for ch in text:
        if ord(ch) < 32 and ch not in {"\n", "\r", "\t"}:
            raise VisualContractError(f"control_char:{field}")
    return text


def _str_in(val: object, allowed: Collection[str]) -> bool:
    return isinstance(val, str) and val in allowed


def _braces_balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _validate_safe_math_label(val: object, *, field: str, allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise VisualContractError(f"invalid_math_label:{field}")
    s = unicodedata.normalize("NFC", val).strip()
    if not s:
        if allow_empty:
            return ""
        raise VisualContractError(f"empty_math_label:{field}")
    if len(s) > 64 or "^^" in s or not _braces_balanced(s):
        raise VisualContractError(f"malformed_math_label:{field}")
    if any(ch in _FORBIDDEN_RAW_CHARS for ch in s):
        raise VisualContractError(f"forbidden_char_math_label:{field}")
    for cmd in _TEX_CMD_RE.findall(s):
        if cmd not in _ALLOWED_LABEL_TEX_CMDS:
            raise VisualContractError(f"forbidden_tex_cmd:{field}:{cmd}")
    return s


def _validate_plot_label(val: object, *, field: str, allow_empty: bool = True) -> str:
    if val is None:
        val = ""
    if not isinstance(val, str):
        raise VisualContractError(f"invalid_plot_label:{field}")
    s = unicodedata.normalize("NFC", val).strip()
    if not s:
        if allow_empty:
            return ""
        raise VisualContractError(f"empty_plot_label:{field}")
    if len(s) > 40 or "^^" in s or not _braces_balanced(s) or not _LABEL_TEXT_RE.fullmatch(s):
        raise VisualContractError(f"invalid_plot_label:{field}")
    for cmd in _TEX_CMD_RE.findall(s):
        if cmd not in _ALLOWED_LABEL_TEX_CMDS:
            raise VisualContractError(f"forbidden_tex_cmd:{field}:{cmd}")
    return s


def _variation_rows(raw: object) -> tuple[str, ...]:
    if raw is None:
        return VARIATION_ROWS[0]
    if not isinstance(raw, (list, tuple)) or tuple(raw) not in VARIATION_ROWS:
        raise VisualContractError("invalid_variation_rows")
    return tuple(raw)


def _variation_fn(raw: object) -> str:
    if raw is None:
        return "y"
    if not _str_in(raw, VARIATION_FUNCTION_NAMES):
        raise VisualContractError("invalid_variation_fn")
    return str(raw)


def _validate_variation_computed(computed: Mapping[str, Any]) -> dict[str, Any]:
    """``fn`` names the rows (y'/y, f'(x)/f(x), g'(x)/g(x)); ``rows: ["sign"]`` is a sign table
    of the derivative only (bảng xét dấu), whose ``ys`` is empty. Defaults are omitted."""
    xs = computed.get("xs")
    d_marks = computed.get("d_marks")
    signs = computed.get("signs")
    arrows = computed.get("arrows")
    ys = computed.get("ys")
    rows = _variation_rows(computed.get("rows"))
    fn = _variation_fn(computed.get("fn"))
    sign_only = rows == ("sign",)
    if (
        not isinstance(xs, list)
        or not 2 <= len(xs) <= MAX_VARIATION_COLS
        or not isinstance(d_marks, list)
        or not isinstance(signs, list)
        or not isinstance(arrows, list)
        or not isinstance(ys, list)
    ):
        raise VisualContractError("invalid_variation_structure")
    n = len(xs)
    if len(d_marks) != n or len(ys) != (0 if sign_only else n) or len(signs) != n - 1 or len(arrows) != n - 1:
        raise VisualContractError("variation_length_mismatch")

    clean_xs: list[dict[str, str]] = []
    for idx, entry in enumerate(xs):
        if not isinstance(entry, Mapping):
            raise VisualContractError(f"invalid_xs:{idx}")
        tex = _validate_safe_math_label(entry.get("tex"), field=f"xs[{idx}].tex")
        exact_raw = entry.get("exact")
        if not isinstance(exact_raw, str) or not _EXACT_VALUE_RE.fullmatch(exact_raw.strip()):
            raise VisualContractError(f"invalid_xs_exact:{idx}")
        clean_xs.append({"tex": tex, "exact": exact_raw.strip()})

    clean_d: list[str] = []
    for idx, dm in enumerate(d_marks):
        if not _str_in(dm, {"", "0", "d"}):
            raise VisualContractError(f"invalid_d_mark:{idx}")
        clean_d.append(str(dm))

    clean_signs: list[str] = []
    for idx, sgn in enumerate(signs):
        if not _str_in(sgn, {"+", "-"}):
            raise VisualContractError(f"invalid_sign:{idx}")
        clean_signs.append(str(sgn))

    clean_arrows: list[str] = []
    for idx, arr in enumerate(arrows):
        if not _str_in(arr, {"up", "down"}):
            raise VisualContractError(f"invalid_arrow:{idx}")
        clean_arrows.append(str(arr))

    clean_ys: list[dict[str, Any]] = []
    for idx, y in enumerate(ys):
        if not isinstance(y, Mapping):
            raise VisualContractError(f"invalid_ys:{idx}")
        ykind = y.get("kind")
        if not _str_in(ykind, {"value", "inf", "jump"}):
            raise VisualContractError(f"invalid_y_kind:{idx}")
        if ykind == "jump":
            if clean_d[idx] != "d":
                raise VisualContractError(f"jump_requires_d_mark:{idx}")
            left = y.get("left")
            right = y.get("right")
            if not isinstance(left, Mapping) or not isinstance(right, Mapping):
                raise VisualContractError(f"jump_requires_both_sides:{idx}")
            clean_ys.append(
                {
                    "kind": "jump",
                    "left": {
                        "v": _validate_safe_math_label(left.get("v"), field=f"ys[{idx}].left.v"),
                        "pos": _validate_pos(left.get("pos"), f"ys[{idx}].left.pos"),
                    },
                    "right": {
                        "v": _validate_safe_math_label(right.get("v"), field=f"ys[{idx}].right.v"),
                        "pos": _validate_pos(right.get("pos"), f"ys[{idx}].right.pos"),
                    },
                }
            )
        else:
            if clean_d[idx] == "d":
                raise VisualContractError(f"d_mark_requires_jump:{idx}")
            clean_ys.append(
                {
                    "kind": str(ykind),
                    "v": _validate_safe_math_label(y.get("v"), field=f"ys[{idx}].v"),
                    "pos": _validate_pos(y.get("pos"), f"ys[{idx}].pos"),
                }
            )

    out: dict[str, Any] = {
        "xs": clean_xs,
        "d_marks": clean_d,
        "signs": clean_signs,
        "arrows": clean_arrows,
        "ys": clean_ys,
    }
    if fn != "y":
        out["fn"] = fn
    if sign_only:
        out["rows"] = list(rows)
    return out


def _validate_pos(pos: object, field: str) -> str:
    if not _str_in(pos, {"bottom", "mid", "top"}):
        raise VisualContractError(f"invalid_pos:{field}")
    return str(pos)


def _validate_plot_computed(computed: Mapping[str, Any]) -> dict[str, Any]:
    win = computed.get("window")
    if not isinstance(win, Mapping):
        raise VisualContractError("invalid_plot_window")
    x0 = _finite_float(win.get("x0"), name="x0")
    x1 = _finite_float(win.get("x1"), name="x1")
    y0 = _finite_float(win.get("y0"), name="y0")
    y1 = _finite_float(win.get("y1"), name="y1")
    if not (x0 < x1 and y0 < y1):
        raise VisualContractError("invalid_plot_window_order")

    segments = computed.get("segments")
    if not isinstance(segments, list) or len(segments) > MAX_PLOT_SEGMENTS:
        raise VisualContractError("invalid_plot_segments")
    total_pts = 0
    clean_segments: list[list[list[float]]] = []
    for s_idx, seg in enumerate(segments):
        if not isinstance(seg, list) or len(seg) < 2:
            raise VisualContractError(f"invalid_segment:{s_idx}")
        clean_seg: list[list[float]] = []
        for p_idx, pt in enumerate(seg):
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise VisualContractError(f"invalid_point:{s_idx}:{p_idx}")
            px = round(_finite_float(pt[0], name="seg_x"), 4)
            py = round(_finite_float(pt[1], name="seg_y"), 4)
            clean_seg.append([px, py])
            total_pts += 1
            if total_pts > MAX_PLOT_TOTAL_POINTS:
                raise VisualContractError("too_many_plot_points")
        clean_segments.append(clean_seg)

    asymptotes_raw = computed.get("asymptotes", [])
    if not isinstance(asymptotes_raw, list) or len(asymptotes_raw) > MAX_PLOT_ASYMPTOTES:
        raise VisualContractError("invalid_asymptotes")
    clean_asym: list[dict[str, Any]] = []
    for idx, asym in enumerate(asymptotes_raw):
        if not isinstance(asym, Mapping):
            raise VisualContractError(f"invalid_asymptote:{idx}")
        atype = asym.get("type")
        if atype == "v":
            clean_asym.append({"type": "v", "x": round(_finite_float(asym.get("x"), name="asym_x"), 4)})
        elif atype == "h":
            clean_asym.append({"type": "h", "y": round(_finite_float(asym.get("y"), name="asym_y"), 4)})
        elif atype == "oblique":
            clean_asym.append(
                {
                    "type": "oblique",
                    "slope": round(_finite_float(asym.get("slope"), name="asym_slope"), 4),
                    "intercept": round(_finite_float(asym.get("intercept"), name="asym_intercept"), 4),
                }
            )
        else:
            raise VisualContractError(f"invalid_asymptote_type:{idx}")

    points_raw = computed.get("points", [])
    if not isinstance(points_raw, list) or len(points_raw) > MAX_PLOT_POINTS:
        raise VisualContractError("invalid_points")
    clean_points: list[dict[str, Any]] = []
    for idx, pt in enumerate(points_raw):
        if not isinstance(pt, Mapping):
            raise VisualContractError(f"invalid_plot_point:{idx}")
        clean_points.append(
            {
                "x": round(_finite_float(pt.get("x"), name=f"pt[{idx}].x"), 4),
                "y": round(_finite_float(pt.get("y"), name=f"pt[{idx}].y"), 4),
                "label": _validate_plot_label(pt.get("label", ""), field=f"points[{idx}].label", allow_empty=True),
                "guides": bool(pt.get("guides", False)),
            }
        )

    ticks_raw = computed.get("ticks", {"x": [], "y": []})
    if not isinstance(ticks_raw, Mapping):
        raise VisualContractError("invalid_ticks")
    clean_ticks: dict[str, list[float]] = {}
    for axis in ("x", "y"):
        vals = ticks_raw.get(axis, [])
        if not isinstance(vals, list) or len(vals) > MAX_PLOT_TICKS:
            raise VisualContractError(f"invalid_ticks:{axis}")
        clean_ticks[axis] = [round(_finite_float(v, name=f"tick_{axis}"), 4) for v in vals]

    axis_raw = computed.get("axis_labels", {"x": "x", "y": "y", "origin": "O"})
    if not isinstance(axis_raw, Mapping):
        raise VisualContractError("invalid_axis_labels")
    clean_axis = {
        "x": _validate_plot_label(axis_raw.get("x", "x"), field="axis_labels.x", allow_empty=False)[:16],
        "y": _validate_plot_label(axis_raw.get("y", "y"), field="axis_labels.y", allow_empty=False)[:16],
        "origin": _validate_plot_label(axis_raw.get("origin", "O"), field="axis_labels.origin", allow_empty=False)[:16],
    }

    return {
        "window": {"x0": round(x0, 4), "x1": round(x1, 4), "y0": round(y0, 4), "y1": round(y1, 4)},
        "segments": clean_segments,
        "asymptotes": clean_asym,
        "points": clean_points,
        "ticks": clean_ticks,
        "axis_labels": clean_axis,
    }


def _validate_chem_computed(computed: Mapping[str, Any]) -> dict[str, Any]:
    atoms = computed.get("atoms")
    bonds = computed.get("bonds")
    view_box = computed.get("viewBox")
    if not isinstance(atoms, list) or not 1 <= len(atoms) <= MAX_CHEM_ATOMS:
        raise VisualContractError("invalid_chem_atoms")
    if not isinstance(bonds, list) or len(bonds) > MAX_CHEM_BONDS:
        raise VisualContractError("invalid_chem_bonds")
    if not isinstance(view_box, (list, tuple)) or len(view_box) != 4:
        raise VisualContractError("invalid_chem_viewbox")

    vx = round(_finite_float(view_box[0], name="viewBox.x", bound=500.0), 4)
    vy = round(_finite_float(view_box[1], name="viewBox.y", bound=500.0), 4)
    vw = round(_finite_float(view_box[2], name="viewBox.w", bound=500.0), 4)
    vh = round(_finite_float(view_box[3], name="viewBox.h", bound=500.0), 4)
    if vw <= 0.0 or vh <= 0.0:
        raise VisualContractError("invalid_chem_viewbox_size")

    clean_atoms: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for idx, atom in enumerate(atoms):
        if not isinstance(atom, Mapping):
            raise VisualContractError(f"invalid_atom:{idx}")
        aid = atom.get("id")
        if isinstance(aid, bool) or not isinstance(aid, int) or aid < 0 or aid in seen_ids:
            raise VisualContractError(f"invalid_atom_id:{idx}")
        seen_ids.add(aid)
        el = atom.get("el")
        if not _str_in(el, _ALLOWED_ELEMENTS):
            raise VisualContractError(f"invalid_atom_el:{idx}")
        charge = atom.get("charge", 0)
        h_count = atom.get("h", 0)
        if isinstance(charge, bool) or not isinstance(charge, int) or not -3 <= charge <= 3:
            raise VisualContractError(f"invalid_atom_charge:{idx}")
        if isinstance(h_count, bool) or not isinstance(h_count, int) or not 0 <= h_count <= 4:
            raise VisualContractError(f"invalid_atom_h:{idx}")
        clean_atoms.append(
            {
                "id": aid,
                "el": el,
                "x": round(_finite_float(atom.get("x"), name=f"atom[{idx}].x", bound=200.0), 4),
                "y": round(_finite_float(atom.get("y"), name=f"atom[{idx}].y", bound=200.0), 4),
                "charge": charge,
                "h": h_count,
            }
        )

    clean_bonds: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for idx, bond in enumerate(bonds):
        if not isinstance(bond, Mapping):
            raise VisualContractError(f"invalid_bond:{idx}")
        a = bond.get("a")
        b = bond.get("b")
        if (
            isinstance(a, bool)
            or isinstance(b, bool)
            or not isinstance(a, int)
            or not isinstance(b, int)
            or a not in seen_ids
            or b not in seen_ids
            or a == b
        ):
            raise VisualContractError(f"invalid_bond_endpoints:{idx}")
        pair = (min(a, b), max(a, b))
        if pair in seen_pairs:
            raise VisualContractError(f"duplicate_bond:{idx}")
        seen_pairs.add(pair)
        order = bond.get("order", 1)
        if isinstance(order, bool) or not isinstance(order, int) or order not in (1, 2, 3):
            raise VisualContractError(f"invalid_bond_order:{idx}")
        clean_bonds.append(
            {
                "a": a,
                "b": b,
                "order": int(order),
                "aromatic": bool(bond.get("aromatic", False)),
            }
        )

    formula = _clean_text_field(computed.get("formula", ""), max_len=64, field="computed.formula")
    if formula and not _FORMULA_RE.fullmatch(formula):
        raise VisualContractError("invalid_chem_formula")
    style = computed.get("style", "condensed_2d")
    if not _str_in(style, _CHEM_STYLES):
        raise VisualContractError("invalid_chem_style")
    name = _clean_text_field(computed.get("name", ""), max_len=80, field="computed.name")

    return {
        "atoms": clean_atoms,
        "bonds": clean_bonds,
        "viewBox": [vx, vy, vw, vh],
        "formula": formula,
        "style": str(style),
        "name": name,
    }


def normalize_plot_view(raw: object) -> Any:
    """Canonical ``function_plot`` ``spec.view``: ``"auto"`` or an object of display options.

    Keys: ``asymptotes`` / ``key_points`` / ``guides`` (bool, default true) and an optional
    ``window`` ``{x0, x1, y0, y1}``. Defaults are dropped so equal views hash equally; a view
    with nothing left is ``"auto"``.
    """
    if raw is None or raw == "auto":
        return "auto"
    if not isinstance(raw, Mapping):
        raise VisualContractError("invalid_plot_view")
    unknown = set(raw) - {"window", *PLOT_VIEW_FLAGS}
    if unknown:
        raise VisualContractError(f"invalid_plot_view_key:{min(unknown)}")
    out: dict[str, Any] = {}
    for flag in PLOT_VIEW_FLAGS:
        if flag in raw:
            value = raw[flag]
            if not isinstance(value, bool):
                raise VisualContractError(f"invalid_plot_view_flag:{flag}")
            if value is False:
                out[flag] = False
    win = raw.get("window")
    if win is not None:
        if not isinstance(win, Mapping) or set(win) != {"x0", "x1", "y0", "y1"}:
            raise VisualContractError("invalid_plot_view_window")
        try:
            x0 = round(_finite_float(win["x0"], name="view.x0", bound=MAX_VIEW_X), 4)
            x1 = round(_finite_float(win["x1"], name="view.x1", bound=MAX_VIEW_X), 4)
            y0 = round(_finite_float(win["y0"], name="view.y0", bound=MAX_VIEW_Y), 4)
            y1 = round(_finite_float(win["y1"], name="view.y1", bound=MAX_VIEW_Y), 4)
        except VisualContractError:
            raise VisualContractError("invalid_plot_view_window") from None
        if x1 - x0 < 1.0 or y1 - y0 < 1.0:
            raise VisualContractError("invalid_plot_view_window")
        out["window"] = {"x0": x0, "x1": x1, "y0": y0, "y1": y1}
    return out or "auto"


def _manual_value(val: object, field: str) -> str:
    if not isinstance(val, str) or not 1 <= len(val.strip()) <= MAX_MANUAL_VALUE_CHARS:
        raise VisualContractError(f"invalid_manual_value:{field}")
    if not _EXACT_VALUE_RE.fullmatch(val.strip()):
        raise VisualContractError(f"invalid_manual_value:{field}")
    return val.strip()


def _validate_manual_table_spec(spec: Mapping[str, Any]) -> None:
    """Shape of a teacher-declared table (``spec.manual``); ``rag.visual.table_engine`` checks
    that its signs, arrows and values agree."""
    manual = spec.get("manual")
    if not isinstance(manual, Mapping) or set(manual) - {"xs", "signs", "marks", "ys"}:
        raise VisualContractError("invalid_manual_table")
    rows = _variation_rows(spec.get("rows"))
    _variation_fn(spec.get("fn"))
    xs, signs, marks, ys = (manual.get(k) for k in ("xs", "signs", "marks", "ys"))
    if not isinstance(xs, list) or not 2 <= len(xs) <= MAX_VARIATION_COLS:
        raise VisualContractError("invalid_manual_xs")
    n = len(xs)
    if not isinstance(signs, list) or len(signs) != n - 1 or any(not _str_in(v, {"+", "-"}) for v in signs):
        raise VisualContractError("invalid_manual_signs")
    if not isinstance(marks, list) or len(marks) != n or any(not _str_in(v, {"", "0", "d"}) for v in marks):
        raise VisualContractError("invalid_manual_marks")
    for idx, x in enumerate(xs):
        _manual_value(x, f"xs[{idx}]")
    if rows == ("sign",):
        if ys not in (None, []):
            raise VisualContractError("manual_sign_table_has_values")
        return
    if not isinstance(ys, list) or len(ys) != n:
        raise VisualContractError("invalid_manual_ys")
    for idx, y in enumerate(ys):
        if marks[idx] == "d":
            if not isinstance(y, Mapping) or set(y) != {"left", "right"}:
                raise VisualContractError(f"invalid_manual_jump:{idx}")
            _manual_value(y["left"], f"ys[{idx}].left")
            _manual_value(y["right"], f"ys[{idx}].right")
        else:
            _manual_value(y, f"ys[{idx}]")


def _validate_spec_structure(kind: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, Mapping) or not spec:
        raise VisualContractError("invalid_spec_object")
    if kind == "variation_table" and "manual" in spec:
        if "function" in spec:
            raise VisualContractError("variation_spec_function_and_manual")
        _validate_manual_table_spec(spec)
    elif kind in ("variation_table", "function_plot"):
        fn = spec.get("function")
        if not isinstance(fn, Mapping):
            raise VisualContractError("invalid_math_spec_function")
        fclass = fn.get("class")
        expr = fn.get("expr")
        if not _str_in(fclass, _FUNCTION_CLASSES):
            raise VisualContractError(f"invalid_function_class:{fclass}")
        if not isinstance(expr, str) or not _EXPR_ASCII_RE.fullmatch(expr.strip()):
            raise VisualContractError("invalid_function_expr")
        if kind == "function_plot" and "view" in spec and normalize_plot_view(spec["view"]) != spec["view"]:
            raise VisualContractError("non_canonical_plot_view")
        if kind == "variation_table":
            _variation_rows(spec.get("rows"))
            _variation_fn(spec.get("fn"))
    elif kind == "chem_structure":
        smiles = spec.get("smiles")
        dict_id = spec.get("dict_id")
        if not (
            (isinstance(smiles, str) and 1 <= len(smiles.strip()) <= MAX_CHEM_SMILES_CHARS)
            or (isinstance(dict_id, str) and bool(dict_id.strip()))
        ):
            raise VisualContractError("invalid_chem_spec_identifier")
        if isinstance(smiles, str) and "%" in smiles:
            raise VisualContractError("chem_spec_percent_ring_forbidden")
    return copy.deepcopy(dict(spec))


def validate_visual_block(block: object, *, require_spec: bool = False) -> dict[str, Any]:
    """Validate and normalize one Dual-Target Visual Block v1 envelope."""
    if not isinstance(block, Mapping):
        raise VisualContractError("invalid_visual_block_type")
    kind = block.get("kind")
    if not _str_in(kind, VISUAL_KINDS):
        raise VisualContractError(f"unknown_visual_kind:{kind}")
    schema_version = block.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != VISUAL_SCHEMA_VERSION:
        raise VisualContractError(f"unsupported_visual_schema_version:{schema_version}")

    origin = block.get("origin")
    if not _str_in(origin, VISUAL_ORIGINS):
        raise VisualContractError(f"invalid_visual_origin:{origin}")
    placement = block.get("placement", "stem")
    if not _str_in(placement, VISUAL_PLACEMENTS):
        raise VisualContractError(f"invalid_visual_placement:{placement}")

    raw_id = block.get("id")
    if not isinstance(raw_id, str) or not _SAFE_ID_RE.fullmatch(raw_id.strip()):
        raise VisualContractError("invalid_visual_block_id")
    raw_id = raw_id.strip()

    # ``option_id`` binds an ``option`` figure to one answer option by its stable id (it follows
    # the option through shuffling); ``option`` without it is a legacy block shown with the stem.
    option_id = block.get("option_id")
    if option_id is not None:
        if not isinstance(option_id, str) or not _SAFE_ID_RE.fullmatch(option_id.strip()):
            raise VisualContractError("invalid_visual_option_id")
        if placement != "option":
            raise VisualContractError("visual_option_id_needs_option_placement")
        option_id = option_id.strip()

    spec_hash_raw = block.get("spec_hash")
    if not isinstance(spec_hash_raw, str) or not _SPEC_HASH_RE.fullmatch(spec_hash_raw.strip()):
        raise VisualContractError("invalid_spec_hash")
    spec_hash = spec_hash_raw.strip()

    computed_raw = block.get("computed")
    if not isinstance(computed_raw, Mapping):
        raise VisualContractError("invalid_computed_object")
    if kind == "variation_table":
        clean_computed = _validate_variation_computed(computed_raw)
    elif kind == "function_plot":
        clean_computed = _validate_plot_computed(computed_raw)
    else:
        clean_computed = _validate_chem_computed(computed_raw)

    caption = _clean_text_field(block.get("caption", ""), max_len=MAX_CAPTION_CHARS, field="caption")
    alt = _clean_text_field(block.get("alt", ""), max_len=MAX_ALT_CHARS, field="alt")

    out: dict[str, Any] = {
        "id": raw_id,
        "kind": str(kind),
        "schema_version": VISUAL_SCHEMA_VERSION,
        "origin": str(origin),
        "placement": str(placement),
        "computed": clean_computed,
        "spec_hash": spec_hash,
        "caption": caption,
        "alt": alt,
    }
    if option_id is not None:
        out["option_id"] = option_id

    has_spec = "spec" in block and block["spec"] is not None
    if require_spec and not has_spec:
        raise VisualContractError("missing_visual_spec")
    if has_spec:
        clean_spec = _validate_spec_structure(str(kind), block["spec"])
        eng_raw = block.get("engine")
        if eng_raw is not None:
            if not isinstance(eng_raw, Mapping):
                raise VisualContractError("invalid_visual_engine")
            ename = str(eng_raw.get("name") or "").strip()
            ev = str(eng_raw.get("version") or "").strip()
            if ename != VISUAL_ENGINE_NAME or not ev:
                raise VisualContractError("invalid_visual_engine_version")
        else:
            ename, ev = VISUAL_ENGINE_NAME, VISUAL_ENGINE_VERSION
        expected_hash = compute_spec_hash(
            str(kind), clean_spec, schema_version=VISUAL_SCHEMA_VERSION, engine_version=ev
        )
        if spec_hash != expected_hash:
            raise VisualContractError("spec_hash_mismatch")
        out["spec"] = clean_spec
        out["engine"] = {"name": ename, "version": ev}

    return out


def public_visual_block(block: object, *, audience: str = "student") -> dict[str, Any] | None:
    """Filter/strip one visual block according to viewer audience.

    - ``audience="student"`` (fail-closed default): strips ``spec`` & ``engine``,
      clears answer-leaking chem ``name`` & ``formula``, and removes any block
      whose ``placement == "solution"`` or fails validation.
    - ``audience="teacher"``: returns the validated copy including ``spec`` when present.
    """
    if not _str_in(audience, {"student", "teacher"}):
        raise VisualContractError(f"invalid_audience:{audience}")
    try:
        clean = validate_visual_block(block, require_spec=False)
    except (ValueError, TypeError):
        return None
    if audience == "student":
        if clean.get("placement") == "solution":
            return None
        clean.pop("spec", None)
        clean.pop("engine", None)
        if clean.get("kind") == "chem_structure":
            clean["computed"]["name"] = ""
            clean["computed"]["formula"] = ""
    return clean
