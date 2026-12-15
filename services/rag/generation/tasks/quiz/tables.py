"""Data tables from the evidence that an item may print with its question (§9.5.5).

IDP projects a table block as a GFM pipe table inside the record text. A quiz
item never writes table content itself: the model may only name one of the
tables enumerated here (``T1``, ``T2``, …) and the validator copies that table
verbatim into ``item["blocks"]`` (Learning's ``ContentBlock`` of kind ``table``).
So a question "Cho bảng số liệu sau…" always shows exactly the book's numbers.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from ....visual.contract import VISUAL_KINDS, validate_visual_block
from .checks import find_latex_syntax_issues
from .figures import is_image_block, same_image

# Print and screen limits (Learning ContentBlock allows 12 headers × 50 rows; the
# PDF uses one tabularx row per line, so keep tables readable on A4).
MIN_COLS, MAX_COLS = 2, 8
MAX_ROWS = 30
MAX_CELL_CHARS = 120
MAX_TABLES = 6
CAPTION_CHARS = 300

_SEPARATOR_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$")
_CAPTION_RE = re.compile(r"^\s*(?:\*\*)?(Bảng|Table)\b", re.IGNORECASE)


def _cells(line: str) -> list[str]:
    body = line.strip()
    body = body.removeprefix("|")
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells, buf, i = [], [], 0
    while i < len(body):
        if body[i] == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if body[i] == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(body[i])
        i += 1
    cells.append("".join(buf).strip())
    return cells


def parse_pipe_tables(text: str) -> list[dict]:
    """Every well-formed pipe table in ``text`` as ``{caption, headers, rows}``."""
    if not isinstance(text, str) or "|" not in text:
        return []
    lines = text.replace("\r\n", "\n").split("\n")
    tables: list[dict] = []
    i = 0
    while i + 1 < len(lines):
        head, sep = lines[i], lines[i + 1]
        if head.strip().startswith("|") and _SEPARATOR_RE.match(sep.strip()):
            headers = _cells(head)
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(_cells(lines[j]))
                j += 1
            caption = ""
            k = i - 1
            while k >= 0 and not lines[k].strip():
                k -= 1
            if k >= 0 and _CAPTION_RE.match(lines[k]) and len(lines[k].strip()) <= CAPTION_CHARS:
                caption = lines[k].strip().strip("*").strip()
            tables.append({"caption": caption, "headers": headers, "rows": rows})
            i = j
            continue
        i += 1
    return tables


def _printable(table: Mapping) -> bool:
    headers, rows = table["headers"], table["rows"]
    if not MIN_COLS <= len(headers) <= MAX_COLS or not 1 <= len(rows) <= MAX_ROWS:
        return False
    if not any(h.strip() for h in headers):
        return False
    if any(len(row) != len(headers) for row in rows):
        return False
    cells = [*headers, *(c for row in rows for c in row), table["caption"]]
    if any(len(c) > MAX_CELL_CHARS for c in cells[:-1]):
        return False
    # A cell the exam printer would reject cannot be shown either.
    return not find_latex_syntax_issues([c for c in cells if c])


def evidence_tables(evidence: Sequence[Mapping]) -> list[dict]:
    """Printable tables of the evidence, numbered ``T1``… in evidence order (duplicates dropped)."""
    out: list[dict] = []
    seen: set[tuple] = set()
    for record in evidence:
        for table in parse_pipe_tables(str(record.get("text") or "")):
            if not _printable(table):
                continue
            key = (tuple(table["headers"]), tuple(tuple(r) for r in table["rows"]))
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": f"T{len(out) + 1}", "record_id": record.get("id"), **table})
            if len(out) >= MAX_TABLES:
                return out
    return out


def table_block(table: Mapping) -> dict:
    """Learning ``ContentBlock`` for a table (copied, never model-written)."""
    return {"kind": "table", "caption": table["caption"][:CAPTION_CHARS],
            "headers": list(table["headers"]), "rows": [list(r) for r in table["rows"]]}


def prompt_tables(tables: Sequence[Mapping]) -> list[dict]:
    """Compact listing for the prompt: the full table is already in the evidence text."""
    return [{"id": t["id"], "caption": t["caption"], "columns": t["headers"], "row_count": len(t["rows"])}
            for t in tables]


# Figures bound to an answer option (``option_id``) come on top of the three ordinary blocks:
# at most one per option, and a choice item has at most five options.
MAX_OPTION_BLOCKS = 5


def valid_blocks(blocks: object, original: object = ()) -> bool:
    """Check a teacher-edited ``blocks`` list.

    Tables must be printable; an image block must be one the item was generated with
    (a teacher may keep or drop a figure, never point it at another document).
    """
    if not isinstance(blocks, list):
        return False
    bound = [b for b in blocks if isinstance(b, dict) and b.get("option_id") is not None]
    if len(blocks) - len(bound) > 3 or len(bound) > MAX_OPTION_BLOCKS:
        return False
    if len({b.get("option_id") for b in bound}) != len(bound):  # one figure per option
        return False
    originals = [b for b in original if is_image_block(b)] if isinstance(original, list) else []
    for block in blocks:
        if is_image_block(block):
            if not any(same_image(block, o) for o in originals):
                return False
            continue
        if isinstance(block, dict) and block.get("kind") in VISUAL_KINDS:
            try:
                validate_visual_block(block, require_spec=False)
            except ValueError:
                return False
            continue
        if not isinstance(block, dict) or block.get("kind") != "table":
            return False
        headers, rows = block.get("headers"), block.get("rows")
        if not isinstance(headers, list) or not all(isinstance(h, str) for h in headers):
            return False
        if not isinstance(rows, list) or not all(
            isinstance(r, list) and len(r) == len(headers) and all(isinstance(c, str) for c in r) for r in rows
        ):
            return False
        if not _printable({"caption": str(block.get("caption") or ""), "headers": headers, "rows": rows}):
            return False
    return True
