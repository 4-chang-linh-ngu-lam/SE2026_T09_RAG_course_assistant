"""Curated THPT chemical dictionary, safe iterative SMILES parser, and 2D layout engine."""

from __future__ import annotations

import math
import re
from collections import Counter, deque
from typing import Any

from .contract import (
    MAX_CHEM_ATOMS,
    MAX_CHEM_BONDS,
    MAX_CHEM_SMILES_CHARS,
    VISUAL_ENGINE_NAME,
    VISUAL_ENGINE_VERSION,
    VISUAL_SCHEMA_VERSION,
    VisualContractError,
    compute_spec_hash,
    validate_visual_block,
)

_SIMPLE_ORGANIC_VALENCES = {"B": 3, "C": 4, "N": 3, "O": 2, "P": 3, "S": 2, "F": 1, "Cl": 1, "Br": 1, "I": 1}
_ALL_ALLOWED_ELEMENTS = frozenset(
    set(_SIMPLE_ORGANIC_VALENCES)
    | {"H", "Na", "K", "Ca", "Mg", "Al", "Fe", "Cu", "Zn", "Ag", "Si"}
)

# Normalized trigonometric vertices for regular polygons (bond length 1.0).
def _hex_ring(cx: float = 0.0, cy: float = 0.0, start_deg: float = 90.0) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(6):
        ang = math.radians(start_deg - i * 60.0)
        pts.append((round(cx + math.cos(ang), 4), round(cy + math.sin(ang), 4)))
    return pts


def _atom(aid: int, el: str, x: float, y: float, h: int = 0, charge: int = 0) -> dict[str, Any]:
    return {"id": aid, "el": el, "x": round(x, 4), "y": round(y, 4), "charge": charge, "h": h}


def _bond(a: int, b: int, order: int = 1, aromatic: bool = False) -> dict[str, Any]:
    return {"a": a, "b": b, "order": order, "aromatic": aromatic}


_S30 = 0.5
_C30 = round(math.cos(math.radians(30.0)), 4)  # 0.8660
_HEX = _hex_ring(0.0, 0.0, 90.0)

# Curated VN THPT Chemistry dictionary (bond length = 1.0 unit).
CHEM_DICTIONARY: dict[str, dict[str, Any]] = {
    "chem:ch4": {
        "name": "Metan",
        "smiles": "C",
        "formula": "CH4",
        "atoms": [_atom(0, "C", 0.0, 0.0, 4)],
        "bonds": [],
    },
    "chem:c2h6": {
        "name": "Etan",
        "smiles": "CC",
        "formula": "C2H6",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "C", 1.0, 0.0, 3)],
        "bonds": [_bond(0, 1, 1)],
    },
    "chem:c2h4": {
        "name": "Etilen",
        "smiles": "C=C",
        "formula": "C2H4",
        "atoms": [_atom(0, "C", 0.0, 0.0, 2), _atom(1, "C", 1.0, 0.0, 2)],
        "bonds": [_bond(0, 1, 2)],
    },
    "chem:c2h2": {
        "name": "Axetilen",
        "smiles": "C#C",
        "formula": "C2H2",
        "atoms": [_atom(0, "C", 0.0, 0.0, 1), _atom(1, "C", 1.0, 0.0, 1)],
        "bonds": [_bond(0, 1, 3)],
    },
    "chem:propane": {
        "name": "Propan",
        "smiles": "CCC",
        "formula": "C3H8",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "C", _C30, _S30, 2), _atom(2, "C", 2 * _C30, 0.0, 3)],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1)],
    },
    "chem:propene": {
        "name": "Propen",
        "smiles": "C=CC",
        "formula": "C3H6",
        "atoms": [_atom(0, "C", 0.0, 0.0, 2), _atom(1, "C", _C30, _S30, 1), _atom(2, "C", 2 * _C30, 0.0, 3)],
        "bonds": [_bond(0, 1, 2), _bond(1, 2, 1)],
    },
    "chem:propyne": {
        "name": "Propin",
        "smiles": "C#CC",
        "formula": "C3H4",
        "atoms": [_atom(0, "C", 0.0, 0.0, 1), _atom(1, "C", 1.0, 0.0, 0), _atom(2, "C", 2.0, 0.0, 3)],
        "bonds": [_bond(0, 1, 3), _bond(1, 2, 1)],
    },
    "chem:butane": {
        "name": "Butan",
        "smiles": "CCCC",
        "formula": "C4H10",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 2),
            _atom(2, "C", 2 * _C30, 0.0, 2),
            _atom(3, "C", 3 * _C30, _S30, 3),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(2, 3, 1)],
    },
    "chem:isobutane": {
        "name": "Isobutan",
        "smiles": "CC(C)C",
        "formula": "C4H10",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "C", _C30, _S30 + 1.0, 3),
            _atom(3, "C", 2 * _C30, 0.0, 3),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(1, 3, 1)],
    },
    "chem:butadiene": {
        "name": "Buta-1,3-đien",
        "smiles": "C=CC=C",
        "formula": "C4H6",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 2),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "C", 2 * _C30, 0.0, 1),
            _atom(3, "C", 3 * _C30, _S30, 2),
        ],
        "bonds": [_bond(0, 1, 2), _bond(1, 2, 1), _bond(2, 3, 2)],
    },
    "chem:benzene": {
        "name": "Benzen",
        "smiles": "c1ccccc1",
        "formula": "C6H6",
        "atoms": [_atom(i, "C", x, y, 1) for i, (x, y) in enumerate(_HEX)],
        "bonds": [_bond(i, (i + 1) % 6, 2 if i % 2 == 0 else 1, aromatic=True) for i in range(6)],
    },
    "chem:toluene": {
        "name": "Toluen",
        "smiles": "Cc1ccccc1",
        "formula": "C7H8",
        "atoms": [
            *[_atom(i, "C", x, y, 0 if i == 0 else 1) for i, (x, y) in enumerate(_HEX)],
            _atom(6, "C", _HEX[0][0], _HEX[0][1] + 1.0, 3),
        ],
        "bonds": [*[_bond(i, (i + 1) % 6, 2 if i % 2 == 0 else 1, aromatic=True) for i in range(6)], _bond(0, 6, 1)],
    },
    "chem:phenol": {
        "name": "Phenol",
        "smiles": "Oc1ccccc1",
        "formula": "C6H6O",
        "atoms": [
            *[_atom(i, "C", x, y, 0 if i == 0 else 1) for i, (x, y) in enumerate(_HEX)],
            _atom(6, "O", _HEX[0][0], _HEX[0][1] + 1.0, 1),
        ],
        "bonds": [*[_bond(i, (i + 1) % 6, 2 if i % 2 == 0 else 1, aromatic=True) for i in range(6)], _bond(0, 6, 1)],
    },
    "chem:styrene": {
        "name": "Stiren",
        "smiles": "C=Cc1ccccc1",
        "formula": "C8H8",
        "atoms": [
            *[_atom(i, "C", x, y, 0 if i == 0 else 1) for i, (x, y) in enumerate(_HEX)],
            _atom(6, "C", _HEX[0][0], _HEX[0][1] + 1.0, 1),
            _atom(7, "C", _HEX[0][0] + _C30, _HEX[0][1] + 1.5, 2),
        ],
        "bonds": [*[_bond(i, (i + 1) % 6, 2 if i % 2 == 0 else 1, aromatic=True) for i in range(6)], _bond(0, 6, 1), _bond(6, 7, 2)],
    },
    "chem:methanol": {
        "name": "Ancol metylic",
        "smiles": "CO",
        "formula": "CH4O",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "O", 1.0, 0.0, 1)],
        "bonds": [_bond(0, 1, 1)],
    },
    "chem:ethanol": {
        "name": "Ancol etylic",
        "smiles": "CCO",
        "formula": "C2H6O",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "C", _C30, _S30, 2), _atom(2, "O", 2 * _C30, 0.0, 1)],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1)],
    },
    "chem:ethylene_glycol": {
        "name": "Etilen glicol",
        "smiles": "OCCO",
        "formula": "C2H6O2",
        "atoms": [
            _atom(0, "O", 0.0, 0.0, 1),
            _atom(1, "C", _C30, _S30, 2),
            _atom(2, "C", 2 * _C30, 0.0, 2),
            _atom(3, "O", 3 * _C30, _S30, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(2, 3, 1)],
    },
    "chem:glycerol": {
        "name": "Glixerol",
        "smiles": "OCC(O)CO",
        "formula": "C3H8O3",
        "atoms": [
            _atom(0, "O", 0.0, 0.0, 1),
            _atom(1, "C", _C30, _S30, 2),
            _atom(2, "C", 2 * _C30, 0.0, 1),
            _atom(3, "O", 2 * _C30, -1.0, 1),
            _atom(4, "C", 3 * _C30, _S30, 2),
            _atom(5, "O", 4 * _C30, 0.0, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(2, 3, 1), _bond(2, 4, 1), _bond(4, 5, 1)],
    },
    "chem:formaldehyde": {
        "name": "Anđehit fomic",
        "smiles": "C=O",
        "formula": "CH2O",
        "atoms": [_atom(0, "C", 0.0, 0.0, 2), _atom(1, "O", 1.0, 0.0, 0)],
        "bonds": [_bond(0, 1, 2)],
    },
    "chem:acetaldehyde": {
        "name": "Anđehit axetic",
        "smiles": "CC=O",
        "formula": "C2H4O",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "C", _C30, _S30, 1), _atom(2, "O", 2 * _C30, 0.0, 0)],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 2)],
    },
    "chem:acetone": {
        "name": "Axeton",
        "smiles": "CC(=O)C",
        "formula": "C3H6O",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 0),
            _atom(2, "O", _C30, _S30 + 1.0, 0),
            _atom(3, "C", 2 * _C30, 0.0, 3),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 2), _bond(1, 3, 1)],
    },
    "chem:formic_acid": {
        "name": "Axit fomic",
        "smiles": "O=CO",
        "formula": "CH2O2",
        "atoms": [_atom(0, "C", 0.0, 0.0, 1), _atom(1, "O", 0.0, 1.0, 0), _atom(2, "O", _C30, -_S30, 1)],
        "bonds": [_bond(0, 1, 2), _bond(0, 2, 1)],
    },
    "chem:acetic_acid": {
        "name": "Axit axetic",
        "smiles": "CC(=O)O",
        "formula": "C2H4O2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 0),
            _atom(2, "O", _C30, _S30 + 1.0, 0),
            _atom(3, "O", 2 * _C30, 0.0, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 2), _bond(1, 3, 1)],
    },
    "chem:acrylic_acid": {
        "name": "Axit acrylic",
        "smiles": "C=CC(=O)O",
        "formula": "C3H4O2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 2),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "C", 2 * _C30, 0.0, 0),
            _atom(3, "O", 2 * _C30, -1.0, 0),
            _atom(4, "O", 3 * _C30, _S30, 1),
        ],
        "bonds": [_bond(0, 1, 2), _bond(1, 2, 1), _bond(2, 3, 2), _bond(2, 4, 1)],
    },
    "chem:lactic_acid": {
        "name": "Axit lactic",
        "smiles": "CC(O)C(=O)O",
        "formula": "C3H6O3",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "O", _C30, _S30 + 1.0, 1),
            _atom(3, "C", 2 * _C30, 0.0, 0),
            _atom(4, "O", 2 * _C30, -1.0, 0),
            _atom(5, "O", 3 * _C30, _S30, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(1, 3, 1), _bond(3, 4, 2), _bond(3, 5, 1)],
    },
    "chem:methyl_formate": {
        "name": "Metyl fomat",
        "smiles": "COC=O",
        "formula": "C2H4O2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "O", _C30, _S30, 0),
            _atom(2, "C", 2 * _C30, 0.0, 1),
            _atom(3, "O", 3 * _C30, _S30, 0),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(2, 3, 2)],
    },
    "chem:ethyl_acetate": {
        "name": "Etyl axetat",
        "smiles": "CC(=O)OCC",
        "formula": "C4H8O2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 0),
            _atom(2, "O", _C30, _S30 + 1.0, 0),
            _atom(3, "O", 2 * _C30, 0.0, 0),
            _atom(4, "C", 3 * _C30, _S30, 2),
            _atom(5, "C", 4 * _C30, 0.0, 3),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 2), _bond(1, 3, 1), _bond(3, 4, 1), _bond(4, 5, 1)],
    },
    "chem:methyl_acrylate": {
        "name": "Metyl acrylat",
        "smiles": "C=CC(=O)OC",
        "formula": "C4H6O2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 2),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "C", 2 * _C30, 0.0, 0),
            _atom(3, "O", 2 * _C30, -1.0, 0),
            _atom(4, "O", 3 * _C30, _S30, 0),
            _atom(5, "C", 4 * _C30, 0.0, 3),
        ],
        "bonds": [_bond(0, 1, 2), _bond(1, 2, 1), _bond(2, 3, 2), _bond(2, 4, 1), _bond(4, 5, 1)],
    },
    "chem:methylamine": {
        "name": "Metylamin",
        "smiles": "CN",
        "formula": "CH5N",
        "atoms": [_atom(0, "C", 0.0, 0.0, 3), _atom(1, "N", 1.0, 0.0, 2)],
        "bonds": [_bond(0, 1, 1)],
    },
    "chem:aniline": {
        "name": "Anilin",
        "smiles": "Nc1ccccc1",
        "formula": "C6H7N",
        "atoms": [
            *[_atom(i, "C", x, y, 0 if i == 0 else 1) for i, (x, y) in enumerate(_HEX)],
            _atom(6, "N", _HEX[0][0], _HEX[0][1] + 1.0, 2),
        ],
        "bonds": [*[_bond(i, (i + 1) % 6, 2 if i % 2 == 0 else 1, aromatic=True) for i in range(6)], _bond(0, 6, 1)],
    },
    "chem:glycine": {
        "name": "Glyxin",
        "smiles": "NCC(=O)O",
        "formula": "C2H5NO2",
        "atoms": [
            _atom(0, "N", 0.0, 0.0, 2),
            _atom(1, "C", _C30, _S30, 2),
            _atom(2, "C", 2 * _C30, 0.0, 0),
            _atom(3, "O", 2 * _C30, -1.0, 0),
            _atom(4, "O", 3 * _C30, _S30, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(2, 3, 2), _bond(2, 4, 1)],
    },
    "chem:alanine": {
        "name": "Alanin",
        "smiles": "CC(N)C(=O)O",
        "formula": "C3H7NO2",
        "atoms": [
            _atom(0, "C", 0.0, 0.0, 3),
            _atom(1, "C", _C30, _S30, 1),
            _atom(2, "N", _C30, _S30 + 1.0, 2),
            _atom(3, "C", 2 * _C30, 0.0, 0),
            _atom(4, "O", 2 * _C30, -1.0, 0),
            _atom(5, "O", 3 * _C30, _S30, 1),
        ],
        "bonds": [_bond(0, 1, 1), _bond(1, 2, 1), _bond(1, 3, 1), _bond(3, 4, 2), _bond(3, 5, 1)],
    },
    "chem:water": {
        "name": "Nước",
        "smiles": "O",
        "formula": "H2O",
        "atoms": [_atom(0, "O", 0.0, 0.0, 2)],
        "bonds": [],
    },
    "chem:ammonia": {
        "name": "Amoniac",
        "smiles": "N",
        "formula": "NH3",
        "atoms": [_atom(0, "N", 0.0, 0.0, 3)],
        "bonds": [],
    },
    "chem:co2": {
        "name": "Cacbon đioxit",
        "smiles": "O=C=O",
        "formula": "CO2",
        "atoms": [_atom(0, "O", -1.0, 0.0, 0), _atom(1, "C", 0.0, 0.0, 0), _atom(2, "O", 1.0, 0.0, 0)],
        "bonds": [_bond(0, 1, 2), _bond(1, 2, 2)],
    },
}

_SMILES_INDEX: dict[str, str] = {entry["smiles"]: key for key, entry in CHEM_DICTIONARY.items()}


def normalize_formula(raw: str) -> str:
    """Normalize a molecular formula (with optional ``()`` groups) into Hill notation."""
    text = re.sub(r"\s+", "", raw or "")
    if not text:
        return ""
    stack: list[Counter[str]] = [Counter()]
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "(":
            if len(stack) >= 16:
                return ""
            stack.append(Counter())
            i += 1
        elif ch == ")":
            if len(stack) <= 1:
                return ""
            i += 1
            num_start = i
            while i < n and text[i].isdigit():
                i += 1
            mult = int(text[num_start:i]) if i > num_start else 1
            if mult < 1 or mult > 500:
                return ""
            group = stack.pop()
            for el, cnt in group.items():
                stack[-1][el] += cnt * mult
        elif ch.isupper():
            i += 1
            el = ch
            if i < n and text[i].islower():
                el += text[i]
                i += 1
            num_start = i
            while i < n and text[i].isdigit():
                i += 1
            cnt = int(text[num_start:i]) if i > num_start else 1
            if cnt < 1 or cnt > 500:
                return ""
            stack[-1][el] += cnt
        else:
            return ""
    if len(stack) != 1 or not stack[0]:
        return ""
    counts = stack[0]
    parts: list[str] = []
    for priority in ("C", "H"):
        if counts[priority]:
            parts.append(f"{priority}{counts[priority] if counts[priority] > 1 else ''}")
            del counts[priority]
    for el in sorted(counts):
        if counts[el]:
            parts.append(f"{el}{counts[el] if counts[el] > 1 else ''}")
    return "".join(parts)


def _formula_from_atoms(atoms: list[dict[str, Any]]) -> str:
    counts: Counter[str] = Counter()
    for atom in atoms:
        counts[atom["el"]] += 1
        if atom.get("h", 0) > 0:
            counts["H"] += int(atom["h"])
    parts: list[str] = []
    for priority in ("C", "H"):
        if counts[priority]:
            parts.append(f"{priority}{counts[priority] if counts[priority] > 1 else ''}")
            del counts[priority]
    for el in sorted(counts):
        if counts[el]:
            parts.append(f"{el}{counts[el] if counts[el] > 1 else ''}")
    return "".join(parts)


def _parse_bracket_atom(token: str) -> tuple[str, int, int | None]:
    m = re.fullmatch(r"([A-Za-z][a-z]?)(?:H(\d*))?(?:([+-])(\d*))?", token)
    if not m:
        raise ValueError(f"invalid_chem_bracket_atom:{token}")
    el_raw, h_raw, sign, chg_num = m.groups()
    el = el_raw[0].upper() + el_raw[1:]
    if el not in _ALL_ALLOWED_ELEMENTS:
        raise ValueError(f"unsupported_chem_element:{el}")
    if h_raw is None:
        h_explicit = 0
    elif h_raw == "":
        h_explicit = 1
    else:
        h_explicit = int(h_raw)
    if not 0 <= h_explicit <= 4:
        raise ValueError("chem_h_out_of_range")
    if sign is None:
        charge = 0
    else:
        mag = int(chg_num) if chg_num else 1
        charge = mag if sign == "+" else -mag
    if not -3 <= charge <= 3:
        raise ValueError("chem_charge_out_of_range")
    return el, charge, h_explicit


def _shortest_path_excluding_edge(
    adj: dict[int, list[int]], start_id: int, end_id: int
) -> list[int]:
    """Return shortest path between ring-closure endpoints excluding their direct edge."""
    skipped_direct = False
    parent: dict[int, int | None] = {start_id: None}
    q: deque[int] = deque([start_id])
    while q:
        u = q.popleft()
        if u == end_id:
            break
        for v in adj[u]:
            if not skipped_direct and ((u == start_id and v == end_id) or (u == end_id and v == start_id)):
                skipped_direct = True
                continue
            if v not in parent:
                parent[v] = u
                q.append(v)
    if end_id not in parent:
        return []
    path: list[int] = []
    cur: int | None = end_id
    while cur is not None:
        path.append(cur)
        cur = parent[cur]
    path.reverse()
    return path


def _spread_tree_angles(in_deg: float, count: int, depth: int) -> list[float]:
    if count == 1:
        offset = -60.0 if depth % 2 == 1 else 60.0
        return [in_deg + offset]
    if count == 2:
        return [in_deg + 60.0, in_deg - 60.0]
    if count == 3:
        return [in_deg, in_deg + 90.0, in_deg - 90.0]
    rev = (in_deg + 180.0) % 360.0
    candidates = [0.0, 90.0, 180.0, 270.0, 45.0, -45.0, 135.0, -135.0]
    return [ang for ang in candidates if abs(((ang - rev + 180.0) % 360.0) - 180.0) > 15.0][:count]


def _spread_root_angles(count: int) -> list[float]:
    if count == 1:
        return [30.0]
    if count == 2:
        return [30.0, 150.0]
    if count == 3:
        return [90.0, -30.0, 210.0]
    if count == 4:
        return [0.0, 90.0, 180.0, 270.0]
    return [i * (360.0 / count) for i in range(count)]


def _parse_linear_smiles(smiles: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Iterative (non-recursive) SMILES parser & safe acyclic/single-ring 2D layout."""
    s = smiles.strip()
    if not s or len(s) > MAX_CHEM_SMILES_CHARS:
        raise ValueError("invalid_chem_smiles_length")
    if "%" in s or "." in s or "@" in s or "/" in s or "\\" in s:
        raise ValueError("unsupported_chem_smiles_feature")

    atoms_raw: list[dict[str, Any]] = []
    bonds: list[dict[str, Any]] = []
    branch_stack: list[int] = []
    open_rings: dict[str, tuple[int, int, bool]] = {}
    ring_closure_pair: tuple[int, int] | None = None
    prev_atom: int | None = None
    pending_order: int = 1
    pending_aromatic: bool = False
    i, n = 0, len(s)

    while i < n:
        ch = s[i]
        if ch == "(":
            if prev_atom is None or len(branch_stack) >= 12:
                raise ValueError("invalid_smiles_branch")
            branch_stack.append(prev_atom)
            pending_order, pending_aromatic = 1, False
            i += 1
            continue
        if ch == ")":
            if not branch_stack:
                raise ValueError("unbalanced_smiles_branch")
            prev_atom = branch_stack.pop()
            pending_order, pending_aromatic = 1, False
            i += 1
            continue
        if ch in "-=#:":
            pending_order = {"-": 1, "=": 2, "#": 3, ":": 1}[ch]
            pending_aromatic = ch == ":"
            i += 1
            continue
        if ch.isdigit():
            if prev_atom is None:
                raise ValueError("invalid_smiles_ring_digit")
            if ch in open_rings:
                if ring_closure_pair is not None:
                    raise ValueError("unsupported_complex_ring_layout")
                start_id, start_ord, start_arom = open_rings.pop(ch)
                order = max(start_ord, pending_order)
                if start_id == prev_atom:
                    raise ValueError("self_loop_ring")
                ring_arom = pending_aromatic or start_arom or (
                    atoms_raw[start_id]["arom"] and atoms_raw[prev_atom]["arom"]
                )
                bonds.append(_bond(start_id, prev_atom, order, aromatic=ring_arom))
                ring_closure_pair = (start_id, prev_atom)
            else:
                if open_rings or ring_closure_pair is not None:
                    raise ValueError("unsupported_complex_ring_layout")
                open_rings[ch] = (prev_atom, pending_order, pending_aromatic)
            pending_order, pending_aromatic = 1, False
            i += 1
            continue
        if ch == "[":
            end = s.find("]", i + 1)
            if end == -1:
                raise ValueError("unclosed_smiles_bracket")
            el, charge, h_exp = _parse_bracket_atom(s[i + 1 : end])
            is_arom = False
            i = end + 1
        elif ch.isalpha():
            if i + 1 < n and s[i : i + 2] in ("Cl", "Br"):
                el = s[i : i + 2]
                is_arom = False
                i += 2
            else:
                is_arom = ch.islower()
                el = ch.upper()
                i += 1
            if el not in _SIMPLE_ORGANIC_VALENCES:
                raise ValueError(f"unsupported_chem_element:{el}")
            charge, h_exp = 0, None
        else:
            raise ValueError(f"invalid_chem_smiles_char:{ch}")

        aid = len(atoms_raw)
        if aid >= MAX_CHEM_ATOMS:
            raise ValueError("too_many_chem_atoms")
        atoms_raw.append(
            {"id": aid, "el": el, "charge": charge, "h_exp": h_exp, "arom": is_arom, "x": 0.0, "y": 0.0}
        )
        if prev_atom is not None:
            if len(bonds) >= MAX_CHEM_BONDS:
                raise ValueError("too_many_chem_bonds")
            arom = pending_aromatic or (is_arom and atoms_raw[prev_atom]["arom"])
            bonds.append(_bond(prev_atom, aid, pending_order, aromatic=arom))
        prev_atom = aid
        pending_order, pending_aromatic = 1, False

    if branch_stack or open_rings:
        raise ValueError("unclosed_smiles_structure")

    # Compute adjacency & formal valence strictly cleanly.
    bond_sum: dict[int, int] = {a["id"]: 0 for a in atoms_raw}
    arom_edges: dict[int, int] = {a["id"]: 0 for a in atoms_raw}
    adj: dict[int, list[int]] = {a["id"]: [] for a in atoms_raw}
    for b in bonds:
        bond_sum[b["a"]] += b["order"]
        bond_sum[b["b"]] += b["order"]
        if b["aromatic"]:
            arom_edges[b["a"]] += 1
            arom_edges[b["b"]] += 1
        adj[b["a"]].append(b["b"])
        adj[b["b"]].append(b["a"])

    # Assign 2D coordinates without overlap: isolate ring cycle polygon vs exocyclic substituents.
    if ring_closure_pair is not None:
        if len(bonds) > len(atoms_raw):
            raise ValueError("unsupported_complex_ring_layout")
        ring_nodes = _shortest_path_excluding_edge(adj, ring_closure_pair[0], ring_closure_pair[1])
        r_len = len(ring_nodes)
        if not 3 <= r_len <= 8:
            raise ValueError("unsupported_complex_ring_layout")
        radius = 1.0 / (2.0 * math.sin(math.pi / r_len))
        placed_coords: dict[int, tuple[float, float]] = {}
        bfs_queue: deque[tuple[int, float, int]] = deque()
        for idx, rid in enumerate(ring_nodes):
            ang_deg = 90.0 - idx * (360.0 / r_len)
            ang = math.radians(ang_deg)
            rx, ry = radius * math.cos(ang), radius * math.sin(ang)
            placed_coords[rid] = (rx, ry)
            atoms_raw[rid]["x"] = round(rx, 4)
            atoms_raw[rid]["y"] = round(ry, 4)
            bfs_queue.append((rid, ang_deg, 1))
        while bfs_queue:
            u, out_deg, depth = bfs_queue.popleft()
            ux, uy = placed_coords[u]
            neighbors = [v for v in adj[u] if v not in placed_coords]
            if not neighbors:
                continue
            angles = (
                [out_deg]
                if len(neighbors) == 1
                else [out_deg + 35.0, out_deg - 35.0]
                if len(neighbors) == 2
                else _spread_tree_angles(out_deg, len(neighbors), depth)
            )
            for idx, v in enumerate(neighbors):
                ang_d = angles[idx % len(angles)]
                vx = ux + math.cos(math.radians(ang_d))
                vy = uy + math.sin(math.radians(ang_d))
                placed_coords[v] = (vx, vy)
                atoms_raw[v]["x"] = round(vx, 4)
                atoms_raw[v]["y"] = round(vy, 4)
                bfs_queue.append((v, ang_d, depth + 1))
    elif atoms_raw:
        placed_coords = {0: (0.0, 0.0)}
        bfs_queue = deque()
        root_neighbors = [v for v in adj[0] if v not in placed_coords]
        root_angles = _spread_root_angles(len(root_neighbors))
        for idx, v in enumerate(root_neighbors):
            ang_d = root_angles[idx]
            vx = math.cos(math.radians(ang_d))
            vy = math.sin(math.radians(ang_d))
            placed_coords[v] = (vx, vy)
            atoms_raw[v]["x"] = round(vx, 4)
            atoms_raw[v]["y"] = round(vy, 4)
            bfs_queue.append((v, ang_d, 1))
        while bfs_queue:
            u, in_deg, depth = bfs_queue.popleft()
            ux, uy = placed_coords[u]
            neighbors = [v for v in adj[u] if v not in placed_coords]
            if not neighbors:
                continue
            angles = _spread_tree_angles(in_deg, len(neighbors), depth)
            for idx, v in enumerate(neighbors):
                ang_d = angles[idx % len(angles)]
                vx = ux + math.cos(math.radians(ang_d))
                vy = uy + math.sin(math.radians(ang_d))
                placed_coords[v] = (vx, vy)
                atoms_raw[v]["x"] = round(vx, 4)
                atoms_raw[v]["y"] = round(vy, 4)
                bfs_queue.append((v, ang_d, depth + 1))

    atoms_out: list[dict[str, Any]] = []
    for atom in atoms_raw:
        aid = atom["id"]
        if atom["h_exp"] is not None:
            h_count = int(atom["h_exp"])
        else:
            base_v = _SIMPLE_ORGANIC_VALENCES.get(atom["el"], 0)
            used_v = bond_sum[aid] + (1 if atom["arom"] and arom_edges[aid] >= 2 else 0)
            if used_v > base_v:
                raise ValueError(f"chem_valence_exceeded:{atom['el']}")
            h_count = base_v - used_v
        atoms_out.append(_atom(aid, atom["el"], atom["x"], atom["y"], h=h_count, charge=atom["charge"]))
    return atoms_out, bonds


def _compute_viewbox(atoms: list[dict[str, Any]], padding: float = 0.85) -> list[float]:
    xs = [float(a["x"]) for a in atoms]
    ys = [float(a["y"]) for a in atoms]
    min_x = round(min(xs) - padding, 4)
    min_y = round(min(ys) - padding, 4)
    width = round(max(xs) - min(xs) + 2.0 * padding, 4)
    height = round(max(ys) - min(ys) + 2.0 * padding, 4)
    return [min_x, min_y, max(width, 1.5), max(height, 1.5)]


def build_chem_structure_block(
    spec: dict[str, Any],
    *,
    block_id: str = "blk_chem_1",
    caption: str = "",
    origin: str = "teacher",
    placement: str = "stem",
    alt: str = "",
    include_name_in_alt: bool = False,
) -> dict[str, Any]:
    """Build a validated ``chem_structure`` visual block from ``dict_id`` or SMILES ``spec``."""
    if not isinstance(spec, dict):
        raise VisualContractError("invalid_chem_spec")
    style = str(spec.get("style") or "condensed_2d")
    dict_id = str(spec.get("dict_id") or "").strip()
    smiles = str(spec.get("smiles") or "").strip()

    entry = None
    if dict_id:
        key = dict_id if dict_id.startswith("chem:") else f"chem:{dict_id}"
        entry = CHEM_DICTIONARY.get(key)
        if entry is None:
            raise ValueError(f"unknown_chem_dict_id:{dict_id}")
    elif smiles:
        matched_key = _SMILES_INDEX.get(smiles)
        if matched_key is not None:
            entry = CHEM_DICTIONARY[matched_key]
            dict_id = matched_key

    if entry is not None:
        atoms = [dict(a) for a in entry["atoms"]]
        bonds = [dict(b) for b in entry["bonds"]]
        formula = entry["formula"]
        name = str(spec.get("name") or entry["name"])
        canonical_smiles = entry["smiles"]
    else:
        if not smiles:
            raise ValueError("chem_spec_missing_smiles_or_dict_id")
        atoms, bonds = _parse_linear_smiles(smiles)
        formula = _formula_from_atoms(atoms)
        name = str(spec.get("name") or "")
        canonical_smiles = smiles

    expected_formula = str(spec.get("expected_formula") or "").strip()
    if expected_formula and normalize_formula(expected_formula) != normalize_formula(formula):
        raise ValueError(f"chem_formula_mismatch:{formula}!={expected_formula}")

    clean_spec = {
        **({"dict_id": dict_id} if dict_id else {}),
        "smiles": canonical_smiles,
        "style": style,
        **({"expected_formula": expected_formula} if expected_formula else {}),
        **({"name": name} if name else {}),
    }
    computed = {
        "atoms": atoms,
        "bonds": bonds,
        "viewBox": _compute_viewbox(atoms),
        "formula": formula,
        "style": style,
        "name": name,
    }
    if alt.strip():
        safe_alt = alt.strip()
    elif include_name_in_alt and name:
        safe_alt = f"Công thức cấu tạo hóa học của {name} ({formula})."
    else:
        safe_alt = f"Công thức cấu tạo hóa học 2D gồm {len(atoms)} nguyên tử khung và {len(bonds)} liên kết."

    block = {
        "id": block_id,
        "kind": "chem_structure",
        "schema_version": VISUAL_SCHEMA_VERSION,
        "origin": origin,
        "placement": placement,
        "spec": clean_spec,
        "computed": computed,
        "engine": {"name": VISUAL_ENGINE_NAME, "version": VISUAL_ENGINE_VERSION},
        "spec_hash": compute_spec_hash("chem_structure", clean_spec),
        "caption": caption,
        "alt": safe_alt,
    }
    return validate_visual_block(block, require_spec=True)
