"""Canonical JSON to Markdown projection and character-span page/section locator.

The single implementation shared by the AI index builder/Tutor (``rag.indexing.canonical_text``)
and the Document service span locator (``app.modules.versions.projection``). Both load this
file by path, so it must stay standard-library only and import nothing from ``idp``: any
drift between the two sides would move citations to the wrong page or section.
"""
from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from collections.abc import Sequence
from typing import Any

# Bump when the projected text can change: AI corpora built from an older
# projection are stale (their spans no longer match the Document locator).
PROJECTION_VERSION = "idp-canonical-projection-4"

_SKIPPED_BLOCK_TYPES = frozenset({
    "PageHeader",
    "PageFooter",
    "PageNumber",
    "Picture",
    "PictureGroup",
    "Diagram",
    "Chart",
})
_HEADING_BLOCK_TYPES = frozenset({"Heading", "SectionHeader", "Title"})

# A figure carries no text of its own, so it is invisible to retrieval. Its printed
# caption ("Hình 2.3. Đồ thị …") is real source text: it is projected at the figure's
# position under the figure's own block id, which lets a citation point at the figure
# (the Document service serves its image). Nothing is invented and an uncaptioned figure
# adds no text.
_FIGURE_BLOCK_TYPES = frozenset({"Picture", "PictureGroup", "Diagram", "Chart"})
MIN_FIGURE_SIDE = 40.0  # page points; smaller is an icon, bullet or logo (same cut as Document figures)
_FIGURE_CAPTION = re.compile(
    r"^\s*(?:hình(?:\s+vẽ)?|đồ\s+thị|sơ\s+đồ|biểu\s+đồ|figure|fig\.?)\s*\d+(?:[.\-]\d+)*",
    re.IGNORECASE,
)
_CAPTION_HOST_TYPES = frozenset({"Caption", "Text"})
_TABLE_CAPTION = re.compile(r"^\s*(?:bảng|table)\s*\d", re.IGNORECASE)
_MAX_UNNUMBERED_CAPTION_CHARS = 200
# Figure references in body text. Both only add metadata (``figure_refs`` on the block's
# page range entry); they never change the projected text.
_FIGURE_LABEL = re.compile(
    r"(?<!\w)(hình(?:\s+vẽ)?|đồ\s+thị|sơ\s+đồ|biểu\s+đồ|figure|fig\.?)\s*(\d+(?:[.\-]\d+)*)",
    re.IGNORECASE,
)
_DEICTIC_FIGURE = re.compile(
    r"(?<!\w)(?:(?:hình|đồ\s+thị|sơ\s+đồ|biểu\s+đồ)(?:\s+vẽ)?\s+(?:bên|dưới|sau|trên|kèm\s+theo)"
    r"|(?:như|theo|quan\s+sát|xem|trong|vào)\s+hình(?:\s+vẽ)?|hình\s+vẽ)(?!\w)",
    re.IGNORECASE,
)
_LABEL_PAGE_WINDOW = 3
# Printed text inside a figure (axis names, part labels, values) taken from the text
# layer or from gated OCR lines. It is projected after the caption, under the figure's
# block id, so a question about "R2" or "điểm cực đại" can reach the figure. Labels from
# the layout detector's own OCR pass (``source == "layout_figure"``) are ungated and are
# not projected; machine descriptions (``description``/``visual_facts``) never are (C7).
_FIGURE_LABEL_SEPARATOR = " · "
_MAX_FIGURE_LABELS = 40
_MAX_FIGURE_LABEL_CHARS = 400
_UNGATED_LABEL_SOURCES = frozenset({"layout_figure"})


def _page_number(page: dict[str, Any], fallback: int) -> int:
    for key in ("page_number", "page_id"):
        value = page.get(key)
        if type(value) is int and value >= 1:
            return value
    return fallback


_FORMULA_BLOCK_TYPES = frozenset({"Equation", "Formula"})
_TABLE_BLOCK_TYPES = frozenset({"Table"})
_GFM_DELIMITER = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_MATH_ENVIRONMENTS = (
    "equation",
    "align",
    "alignat",
    "gather",
    "multline",
    "flalign",
    "eqnarray",
    "displaymath",
    "math",
    "split",
    "cases",
)
_MATH_ENV = re.compile(
    r"^\\begin\{(?P<env>" + "|".join(_MATH_ENVIRONMENTS) + r")(?P<star>\*?)\}"
    r"([\s\S]+?)\\end\{(?P=env)(?P=star)\}$"
)
_BLANK_LINE = re.compile(r"\r?\n[ \t]*\r?\n")
_UNESCAPED_PIPE = re.compile(r"(?<!\\)(?:\\\\)*\|")


_MAX_SPAN_COLUMNS = 50
_MAX_SPAN_ROWS = 200


def _unescaped_at(text: str, pos: int) -> bool:
    backslashes = 0
    k = pos - 1
    while k >= 0 and text[k] == "\\":
        backslashes += 1
        k -= 1
    return backslashes % 2 == 0


def _inline_math_spans(text: str) -> list[tuple[int, int]]:
    """Find inline $...$ and \\(...\\) spans inside a table cell without cross-line spanning."""
    spans: list[tuple[int, int]] = []
    pos = 0
    length = len(text)
    while pos < length:
        if text[pos] == "$" and _unescaped_at(text, pos):
            if pos + 1 < length and text[pos + 1] == "$":
                close = text.find("$$", pos + 2)
                while close != -1 and not _unescaped_at(text, close):
                    close = text.find("$$", close + 2)
                if close != -1:
                    spans.append((pos, close + 2))
                    pos = close + 2
                    continue
                pos += 2
                continue
            close = text.find("$", pos + 1)
            while close != -1 and not _unescaped_at(text, close):
                close = text.find("$", close + 1)
            if close != -1:
                spans.append((pos, close + 1))
                pos = close + 1
                continue
        elif text.startswith(r"\(", pos) and _unescaped_at(text, pos):
            close = text.find(r"\)", pos + 2)
            while close != -1 and not _unescaped_at(text, close):
                close = text.find(r"\)", close + 2)
            if close != -1:
                spans.append((pos, close + 2))
                pos = close + 2
                continue
        pos += 1
    return spans


def _escape_pipes(text: str) -> str:
    spans = _inline_math_spans(text)
    if not spans:
        return _UNESCAPED_PIPE.sub(lambda m: m.group(0)[:-1] + r"\|", text)

    def _replace_math(segment: str, *, offset_base: int) -> str:
        def _sub(m: re.Match[str]) -> str:
            end_in_seg = m.end()
            next_ch = segment[end_in_seg] if end_in_seg < len(segment) else ""
            rep = r"\vert " if next_ch.isalpha() else r"\vert"
            return m.group(0)[:-1] + rep

        del offset_base
        return _UNESCAPED_PIPE.sub(_sub, segment)

    parts: list[str] = []
    cursor = 0
    for a, b in spans:
        if cursor < a:
            parts.append(_UNESCAPED_PIPE.sub(lambda m: m.group(0)[:-1] + r"\|", text[cursor:a]))
        parts.append(_replace_math(text[a:b], offset_base=a))
        cursor = b
    if cursor < len(text):
        parts.append(_UNESCAPED_PIPE.sub(lambda m: m.group(0)[:-1] + r"\|", text[cursor:]))
    return "".join(parts)


class _HtmlTable(HTMLParser):
    """Cells of a single HTML table with their spans; a nested table is unsupported."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # (text, colspan, rowspan, is_header_cell)
        self.rows: list[list[tuple[str, int, int, bool]]] = []
        self.cell: list[str] | None = None
        self.cell_meta: tuple[int, int, bool] = (1, 1, False)
        self.tables = 0
        self.unsupported = False

    def _flush_cell(self) -> None:
        if self.cell is not None and self.rows:
            text = _escape_pipes(" ".join("".join(self.cell).split()))
            self.rows[-1].append((text, *self.cell_meta))
        self.cell = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._flush_cell()
            self.tables += 1
        elif tag == "tr":
            self._flush_cell()
            self.rows.append([])
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")
        elif tag in {"td", "th"}:
            self._flush_cell()
            spans = {name: (value or "1").strip() for name, value in attrs if name in {"colspan", "rowspan"}}
            try:
                colspan, rowspan = int(spans.get("colspan", "1")), int(spans.get("rowspan", "1"))
            except ValueError:
                colspan = rowspan = 1
                self.unsupported = True
            if not self.rows or not 1 <= colspan <= _MAX_SPAN_COLUMNS or not 1 <= rowspan <= _MAX_SPAN_ROWS:
                self.unsupported = True
            self.cell = []
            self.cell_meta = (colspan, rowspan, tag == "th")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th", "tr", "table"}:
            self._flush_cell()

    def close(self) -> None:
        self._flush_cell()
        super().close()

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)


def _expand_spans(rows: list[list[tuple[str, int, int, bool]]]) -> list[list[tuple[str, bool]]] | None:
    """Grid of (text, is_header) with every merged cell's value repeated in each slot it covers."""
    grid: list[list[tuple[str, bool]]] = []
    carry: dict[int, tuple[str, int, bool]] = {}  # column -> (text, rows still covered, header)
    for row in rows:
        out: list[tuple[str, bool]] = []
        cells = list(row)
        col = 0
        while cells or any(c >= col for c in carry):
            if col in carry:
                text, left, header = carry[col]
                out.append((text, header))
                if left > 1:
                    carry[col] = (text, left - 1, header)
                else:
                    del carry[col]
                col += 1
                continue
            if not cells:
                out.append(("", False))  # a later column is still covered from above
                col += 1
                continue
            text, colspan, rowspan, header = cells.pop(0)
            for _ in range(colspan):
                if col in carry:
                    return None
                out.append((text, header))
                if rowspan > 1:
                    carry[col] = (text, rowspan - 1, header)
                col += 1
        grid.append(out)
    return grid


def _header_row(grid: list[list[tuple[str, bool]]]) -> tuple[list[str], int]:
    """Collapse leading all-<th> rows into one header ("Nhóm / Cột"); else the first row."""
    count = 0
    while count < len(grid) - 1 and grid[count] and all(header for _, header in grid[count]):
        count += 1
    if count <= 1:
        return [text for text, _ in grid[0]], 1
    header: list[str] = []
    for column in range(len(grid[0])):
        parts: list[str] = []
        for row in grid[:count]:
            text = row[column][0]
            if text and text not in parts:
                parts.append(text)
        header.append(" / ".join(parts))
    return header, count


def _html_table_markdown(html: str) -> str:
    """A GFM pipe table for an HTML table (merged cells expanded), or "" to keep the block's text."""
    parser = _HtmlTable()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, ValueError):
        return ""
    if parser.unsupported or parser.tables != 1 or not parser.rows:
        return ""
    grid = _expand_spans(parser.rows)
    if grid is None:
        return ""
    grid = [row for row in grid if row]
    if len(grid) < 2:
        return ""
    width = max(len(row) for row in grid)
    if any(len(row) != width for row in grid):
        return ""
    header, body_start = _header_row(grid)
    body = [[text for text, _ in row] for row in grid[body_start:]]
    if not any(header) or not body:
        return ""
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


def _structured_markdown(block: dict[str, Any]) -> str:
    """The block's Markdown when it keeps structure that `text` flattens.

    Display formulas keep their `$$` delimiters (chunking then treats them as
    atoms) and tables keep their rows (row-split under a repeated header).
    Anything else, or a structure that does not parse, keeps `text`.
    """
    block_type = block.get("type") or block.get("block_type")
    markdown = block.get("markdown")
    value = markdown.strip() if isinstance(markdown, str) and markdown.strip() else ""
    if block_type in _FORMULA_BLOCK_TYPES:
        if not value:
            return ""
        for left, right in (("$$", "$$"), ("\\[", "\\]")):
            if (value.startswith(left) and value.endswith(right) and len(value) > 4
                    and value[2:-2].strip() and left not in value[2:-2] and right not in value[2:-2]
                    and not _BLANK_LINE.search(value)):
                return value
        env_match = _MATH_ENV.fullmatch(value)
        if env_match:
            closing = f"\\end{{{env_match['env']}{env_match['star']}}}"
            body = env_match.group(3)
            if body.strip() and closing not in body and not _BLANK_LINE.search(value):
                return value
        return ""
    if block_type in _TABLE_BLOCK_TYPES:
        if value:
            if value.lower().startswith("<table"):
                html_md = _html_table_markdown(value)
                if html_md:
                    return html_md
            else:
                lines = value.splitlines()
                if len(lines) >= 3 and "|" in lines[0] and _GFM_DELIMITER.match(lines[1]):
                    return value
        table_html = block.get("table_html")
        if isinstance(table_html, str) and table_html.strip().lower().startswith("<table"):
            return _html_table_markdown(table_html.strip())
    return ""


def _block_is_held(block: dict[str, Any]) -> bool:
    return bool(block.get("held")) and block.get("review_approved") is not True


_TCVN3_MAP: dict[str, str] = {
    "\u00a1": "Ă", "\u00a2": "Â", "\u00a3": "Ê", "\u00a4": "Ô", "\u00a5": "Ơ", "\u00a6": "Ư", "\u00a7": "Đ",
    "\u00a8": "ă", "\u00a9": "â", "\u00aa": "ê", "\u00ab": "ô", "\u00ac": "ơ", "\u00ad": "ư", "\u00ae": "đ",
    "\u00b5": "à", "\u00b6": "ả", "\u00b7": "ã", "\u00b8": "á", "\u00b9": "ạ",
    "\u00bb": "ằ", "\u00bc": "ẳ", "\u00bd": "ẵ", "\u00be": "ắ", "\u00c6": "ặ",
    "\u00c7": "ầ", "\u00c8": "ẩ", "\u00c9": "ẫ", "\u00ca": "ấ", "\u00cb": "ậ",
    "\u00cc": "è", "\u00ce": "ẻ", "\u00cf": "ẽ", "\u00d0": "é", "\u00d1": "ẹ",
    "\u00d2": "ề", "\u00d3": "ể", "\u00d4": "ễ", "\u00d5": "ế", "\u00d6": "ệ",
    "\u00d7": "ì", "\u00d8": "ỉ", "\u00dc": "ĩ", "\u00dd": "í", "\u00de": "ị",
    "\u00df": "ò", "\u00e1": "ỏ", "\u00e2": "õ", "\u00e3": "ó", "\u00e4": "ọ",
    "\u00e5": "ồ", "\u00e6": "ổ", "\u00e7": "ỗ", "\u00e8": "ố", "\u00e9": "ộ",
    "\u00ea": "ờ", "\u00eb": "ở", "\u00ec": "ỡ", "\u00ed": "ớ", "\u00ee": "ợ",
    "\u00ef": "ù", "\u00f1": "ủ", "\u00f2": "ũ", "\u00f3": "ú", "\u00f4": "ụ",
    "\u00f5": "ừ", "\u00f6": "ử", "\u00f7": "ữ", "\u00f8": "ứ", "\u00f9": "ự",
    "\u00fa": "ỳ", "\u00fb": "ỷ", "\u00fc": "ỹ", "\u00fd": "ý", "\u00fe": "ỵ",
}
_TCVN3_TRANS = str.maketrans(_TCVN3_MAP)
_TCVN3_SIG_RE = re.compile(
    r"(?:[A-Za-z][µ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþ¨©ª«¬®§]"
    r"|[§®¨©ª«¬¡¢£¤¥¦ÞÐÑÒÓÔÕÖØÜßäåæçëîïñö÷øùûüþ][A-Za-zµ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþ])"
)
_UNICODE_VI_RE = re.compile(r"[\u0102\u0103\u0110\u0111\u0128\u0129\u0168\u0169\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9]")
_TCVN3_MINUS_RE = re.compile(
    r"(?<=[A-Za-z®§])\u2212(?=[A-Za-zµ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþª«¬¨©\s.,;:!?)]|$)"
)


def _decode_legacy_tcvn3_if_needed(text: str) -> str:
    if not text or len(text) < 4 or _UNICODE_VI_RE.search(text):
        return text
    hits = _TCVN3_SIG_RE.findall(text)
    if len(hits) >= 2 or (len(hits) == 1 and len(text.strip()) <= 24 and any(ch in text for ch in "§®Þµ¶¸¹ª«¬ÕÊ")):
        return unicodedata.normalize("NFC", _TCVN3_MINUS_RE.sub("ư", text).translate(_TCVN3_TRANS))
    return text


def _raw_block_readable_text(block: dict[str, Any]) -> str:
    structured = _structured_markdown(block)
    if structured:
        return _decode_legacy_tcvn3_if_needed(structured)
    raw = block.get("text") or block.get("markdown") or ""
    return _decode_legacy_tcvn3_if_needed(raw.strip()) if isinstance(raw, str) else ""


def _block_text(block: dict[str, Any]) -> str:
    if (
        not isinstance(block, dict)
        or block.get("excluded")
        or block.get("excluded_from_content")
        or _block_is_held(block)
        or block.get("retrieval_eligible") is False
        or (block.get("type") or block.get("block_type")) in _SKIPPED_BLOCK_TYPES
    ):
        return ""
    return _raw_block_readable_text(block)


# A held body block or an untranscribed region (IDP gap placeholder) leaves a
# marker so retrieval and generation know part of the page exists but is not
# usable, instead of treating it as absent. Markers are never quotable
# (``rag/citations/source_quotes.py``) and carry no document content.
UNAVAILABLE_OPEN, UNAVAILABLE_CLOSE = "\u27e6", "\u27e7"
_UNAVAILABLE_PREFIX = "Phần tài liệu chưa dùng được: "
_GAP_SOURCES = frozenset({"structured_region", "ocr_region_recovery"})
_GAP_CODES = frozenset({"EMPTY_BLOCK", "TABLE_EMPTY"})
_SUPERSEDED_CODES = frozenset({"LINE_SUPERSEDED"})
_UNAVAILABLE_KIND = {"Table": "bảng", "Equation": "công thức", "Formula": "công thức"}


def _unavailable_kind(block: dict[str, Any]) -> str | None:
    """Label of a body block the Tutor may not use, or ``None`` for usable/irrelevant blocks."""
    if (
        not isinstance(block, dict)
        or block.get("excluded")
        or block.get("excluded_from_content")
        or (block.get("retrieval_eligible") is False and not _block_is_held(block))
    ):
        return None
    block_type = block.get("type") or block.get("block_type")
    if block_type in _SKIPPED_BLOCK_TYPES or block_type in _HEADING_BLOCK_TYPES:
        return None
    codes = {f.get("code") for f in block.get("review_flags") or () if isinstance(f, dict)}
    if codes & _SUPERSEDED_CODES:
        return None
    readable = _raw_block_readable_text(block)
    if readable:
        if not _block_is_held(block):
            return None
    else:
        if block.get("source") not in _GAP_SOURCES and not codes & _GAP_CODES:
            return None
    return _UNAVAILABLE_KIND.get(block_type, "đoạn văn")


def unavailable_marker(kinds: Sequence[str]) -> str:
    return f"{UNAVAILABLE_OPEN}{_UNAVAILABLE_PREFIX}{', '.join(kinds)}{UNAVAILABLE_CLOSE}"


def _heading_level(block: dict[str, Any]) -> int | None:
    for key in ("heading_level", "level"):
        value = block.get(key)
        if type(value) is int and 1 <= value <= 6:
            return value
    if (block.get("type") or block.get("block_type")) == "Title":
        return 1
    return None


def _block_meta(block: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(block, dict):
        return None
    meta: dict[str, Any] = {}
    block_id = block.get("block_id")
    if isinstance(block_id, str) and block_id:
        meta["block_id"] = block_id
    bbox = block.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        meta["bbox"] = list(bbox)
    return meta or None


def _format_heading(text: str, level: int | None = None) -> tuple[str, str | None]:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if not collapsed:
        return "", None
    match = re.match(r"^(#{1,6})[ \t]+(.+?)$", collapsed)
    if match:
        title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", match[2]).strip()
        if title:
            return collapsed, title
        return "", None
    depth = level if type(level) is int and 1 <= level <= 6 else 2
    return f"{'#' * depth} {collapsed}", collapsed


def _format_block(block: dict[str, Any]) -> tuple[str, str | None]:
    text = _block_text(block)
    if not text:
        return "", None
    block_type = block.get("type") or block.get("block_type")
    if block_type in _HEADING_BLOCK_TYPES:
        return _format_heading(text, _heading_level(block))
    return text, None


# A heading held only because its OCR read is unverified or low-scored still
# names the section its eligible body belongs to. Without it a formula under
# "2. CÁC TÍNH CHẤT CỦA PHÉP NHÂN VECTƠ VỚI MỘT SỐ" is indexed as bare LaTeX
# that no Vietnamese question can reach. It is kept only as a Markdown heading,
# which chunking stores as section metadata, never as quotable body text.
_CONTEXT_HEADING_REASONS = frozenset({
    "LOW_CONFIDENCE",
    "UNVERIFIED_SOURCE",
    "OCR_REGION_DISAGREEMENT",
    "STRUCTURED_BUDGET_EXHAUSTED",
})
_CONTEXT_HEADING_MAX_CHARS = 160


def _context_heading(block: dict[str, Any]) -> str:
    if (
        not isinstance(block, dict)
        or not _block_is_held(block)
        or block.get("excluded")
        or block.get("excluded_from_content")
        or block.get("retrieval_eligible") is False
        or (block.get("type") or block.get("block_type")) not in _HEADING_BLOCK_TYPES
    ):
        return ""
    reasons = block.get("hold_reasons")
    if not isinstance(reasons, list) or not reasons or not set(reasons) <= _CONTEXT_HEADING_REASONS:
        return ""
    raw = block.get("text")
    text = raw.strip() if isinstance(raw, str) else ""
    if not text or len(text) > _CONTEXT_HEADING_MAX_CHARS or "\\" in text or "$" in text:
        return ""
    return text if any(c.isalpha() for c in text) else ""


def _body_follows(blocks: list[Any], start: int) -> bool:
    """True if eligible body text follows before the next heading block."""
    for block in blocks[start:]:
        if isinstance(block, dict) and (block.get("type") or block.get("block_type")) in _HEADING_BLOCK_TYPES:
            return False
        if _block_text(block):
            return True
    return False


def _block_type(block: Any) -> Any:
    return block.get("type") or block.get("block_type") if isinstance(block, dict) else None


def _figure_label_text(block: Any) -> str:
    """Printed labels of a content figure joined for retrieval, or ``""``."""
    if not isinstance(block, dict) or block.get("source") in _UNGATED_LABEL_SOURCES:
        return ""
    seen: set[str] = set()
    labels: list[str] = []
    for label in block.get("visual_labels") or ():
        text = label.get("text") if isinstance(label, dict) else None
        if not isinstance(text, str):
            continue
        text = " ".join(text.split())
        if not any(ch.isalnum() for ch in text) or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        labels.append(text)
        if len(labels) >= _MAX_FIGURE_LABELS:
            break
    joined = _FIGURE_LABEL_SEPARATOR.join(labels)
    # One or two bare symbols ("O", "x") carry nothing a query could match.
    if sum(ch.isalnum() for ch in joined) < 4:
        return ""
    return joined[:_MAX_FIGURE_LABEL_CHARS].rstrip()


def _is_content_figure(block: Any) -> bool:
    """A figure worth citing: not decorative, not held, with a bbox of real size or a stored image."""
    if (
        not isinstance(block, dict)
        or _block_type(block) not in _FIGURE_BLOCK_TYPES
        or block.get("excluded")
        or block.get("excluded_from_content")
        or block.get("figure_kind") == "decorative"
        or block.get("retrieval_eligible") is False
        or _block_is_held(block)
    ):
        return False
    bbox = block.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            x1, y1, x2, y2 = (float(v) for v in bbox)
        except (TypeError, ValueError):
            return False
        return x2 - x1 >= MIN_FIGURE_SIDE and y2 - y1 >= MIN_FIGURE_SIDE
    return any(isinstance(a, str) and a for a in block.get("asset_paths") or ())


def _norm_text(value: Any) -> str:
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""


def _caption_block_text(block: Any) -> str:
    """Usable caption text of a caption host block, or ``""``.

    A layout ``Caption`` block is a caption whatever it says (a table caption excepted);
    a plain ``Text`` block counts only when it starts with a figure label ("Hình 2.3").
    """
    kind = _block_type(block)
    if kind not in _CAPTION_HOST_TYPES:
        return ""
    text = _block_text(block)
    if not text or _TABLE_CAPTION.match(text):
        return ""
    if _FIGURE_CAPTION.match(text):
        return text
    if kind == "Caption" and len(text) <= _MAX_UNNUMBERED_CAPTION_CHARS:
        return text
    return ""


def _caption_source(blocks: list[Any], figure: dict[str, Any], caption: str, used: set[int]) -> int | None:
    """Index of the block the IDP copied ``figure.caption`` from (it keeps that block too)."""
    order = figure.get("caption_block_order")
    target = _norm_text(caption)
    for j, block in enumerate(blocks):
        if j in used or block is figure or _block_type(block) not in _CAPTION_HOST_TYPES:
            continue
        if (order is not None and block.get("order") == order) or (
            target and _norm_text(_raw_block_readable_text(block)) == target
        ):
            return j
    return None


def _figure_caption_plan(
    blocks: list[Any],
) -> tuple[dict[int, tuple[str, dict[str, Any]]], set[int]]:
    """Plan which figure takes which caption.

    Returns ``(emit, skip)``: ``emit[i]`` is the caption text projected at block index ``i``
    under a figure's metadata; ``skip`` holds the block indexes folded into those entries
    (the caption block, or the figure block when its caption precedes it). Caption text is
    always text printed in the document: a caption the IDP attached to the figure is used
    only when the block it came from is found (or it reads as a numbered figure caption).
    """
    emit: dict[int, tuple[str, dict[str, Any]]] = {}
    skip: set[int] = set()
    used: set[int] = set()
    count = len(blocks)

    def take(i: int, j: int, text: str) -> None:
        used.update((i, j))
        if j > i:
            emit[i] = (text, blocks[i])
            skip.add(j)
        else:
            emit[j] = (text, blocks[i])
            skip.add(i)

    for i, block in enumerate(blocks):
        if i in used or not _is_content_figure(block):
            continue
        attached = block.get("caption")
        if isinstance(attached, str) and attached.strip():
            j = _caption_source(blocks, block, attached, used)
            if j is not None:
                text = _caption_block_text(blocks[j])
                if text:
                    take(i, j, text)
                # A held or non-caption source stays where it is (held → unavailable marker).
                continue
            if _FIGURE_CAPTION.match(attached):
                emit[i] = (attached.strip(), block)
                used.add(i)
                continue
        own = block.get("text")
        if isinstance(own, str) and _FIGURE_CAPTION.match(own):
            emit[i] = (own.strip(), block)
            used.add(i)
            continue
        after = i + 1 if i + 1 < count and i + 1 not in used and _caption_block_text(blocks[i + 1]) else None
        before = i - 1 if i >= 1 and i - 1 not in used and _caption_block_text(blocks[i - 1]) else None
        if after is not None and before is not None and i + 2 < count and _is_content_figure(blocks[i + 2]):
            after = None  # the caption below belongs to the next figure
        chosen = after if after is not None else before
        if chosen is not None:
            take(i, chosen, _caption_block_text(blocks[chosen]))
    return emit, skip


def _label_key(kind: str, number: str) -> str:
    kind = _norm_text(kind).replace(" vẽ", "").rstrip(".")
    if kind == "fig":
        kind = "figure"
    return f"{kind} {number.replace('-', '.')}"


def _figure_labels(caption: str) -> set[str]:
    match = _FIGURE_CAPTION.match(caption)
    if not match:
        return set()
    label = _FIGURE_LABEL.match(caption.strip())
    return {_label_key(label.group(1), label.group(2))} if label else set()


def _figure_block_id(block: Any) -> str | None:
    block_id = block.get("block_id") if isinstance(block, dict) else None
    return block_id if isinstance(block_id, str) and block_id else None


_DEICTIC_BLOCK_WINDOW = 8


def _box(block: Any) -> tuple[float, float, float, float] | None:
    bbox = block.get("bbox") if isinstance(block, dict) else None
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            x1, y1, x2, y2 = (float(v) for v in bbox)
        except (TypeError, ValueError):
            return None
        return x1, y1, x2, y2
    return None


def _box_gap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return (dx * dx + dy * dy) ** 0.5


class _FigureRefs:
    """Links body text to the figures it talks about, from printed text only.

    * A label ("xem Hình 2.3") links to the figure captioned with that label on the
      nearest page within ``_LABEL_PAGE_WINDOW`` (numbering restarts per chapter); on the
      same page the nearest block wins, and an exact tie links nothing.
    * A deictic phrase ("đồ thị như hình bên", "quan sát hình vẽ") links to a content figure
      at most ``_DEICTIC_BLOCK_WINDOW`` blocks away on the same page: the geometrically
      nearest one when both have a bbox (a figure "bên" sits beside its text), otherwise the
      next one, else the previous one. The block window matters for formats without real
      pages: a DOCX is a single "page".
    """

    def __init__(self, plans: dict[int, tuple[int, list[Any], dict[int, tuple[str, dict[str, Any]]]]]):
        # plans: page position -> (printed page number, blocks, caption plan)
        self._figures: dict[int, list[tuple[int, str, tuple[float, float, float, float] | None]]] = {}
        self._labels: dict[str, list[tuple[int, int, int, str]]] = {}
        for page_index, (page_number, blocks, emit) in plans.items():
            figures = []
            positions: dict[str, int] = {}
            for index, block in enumerate(blocks):
                if _is_content_figure(block) and (block_id := _figure_block_id(block)):
                    figures.append((index, block_id, _box(block)))
                    positions[block_id] = index
            self._figures[page_index] = figures
            for caption, figure in emit.values():
                block_id = _figure_block_id(figure)
                if block_id:
                    for key in _figure_labels(caption):
                        self._labels.setdefault(key, []).append(
                            (page_number, page_index, positions.get(block_id, 0), block_id)
                        )

    def _by_label(self, key: str, page_index: int, page_number: int, block_index: int) -> str | None:
        ranked = sorted(
            (abs(p - page_number), abs(b - block_index) if pi == page_index else 0, fid)
            for p, pi, b, fid in self._labels.get(key) or ()
            if abs(p - page_number) <= _LABEL_PAGE_WINDOW
        )
        if not ranked or (len(ranked) > 1 and ranked[0][:2] == ranked[1][:2]):
            return None
        return ranked[0][2]

    def _by_deixis(self, page_index: int, block_index: int, box) -> str | None:
        near = [
            (index, block_id, fbox)
            for index, block_id, fbox in self._figures.get(page_index) or ()
            if abs(index - block_index) <= _DEICTIC_BLOCK_WINDOW
        ]
        if not near:
            return None
        if box is not None and all(fbox is not None for _, _, fbox in near):
            return min(near, key=lambda f: (_box_gap(box, f[2]), f[0] < block_index, abs(f[0] - block_index)))[1]
        after = [block_id for index, block_id, _ in near if index > block_index]
        before = [block_id for index, block_id, _ in near if index < block_index]
        return after[0] if after else before[-1]

    def refs(self, page_index: int, page_number: int, block_index: int, text: str, box=None) -> list[str]:
        found: list[str] = []
        for match in _FIGURE_LABEL.finditer(text):
            target = self._by_label(_label_key(match.group(1), match.group(2)), page_index, page_number, block_index)
            if target and target not in found:
                found.append(target)
        if not found and _DEICTIC_FIGURE.search(text):
            target = self._by_deixis(page_index, block_index, box)
            if target:
                found.append(target)
        return found


def _with_meta(meta: dict[str, Any] | None, **extra: Any) -> dict[str, Any] | None:
    extra = {k: v for k, v in extra.items() if v}
    if not extra:
        return meta
    return {**(meta or {}), **extra}


def _extract_pages(
    artifact: dict[str, Any],
) -> list[tuple[int, list[tuple[str, str | None, dict[str, Any] | None]]]]:
    if not isinstance(artifact, dict):
        return []
    reader_pages = artifact.get("reader_pages")
    if isinstance(reader_pages, list):
        extracted: list[tuple[int, list[tuple[str, str | None, dict[str, Any] | None]]]] = []
        for idx, page in enumerate(reader_pages, 1):
            if not isinstance(page, dict):
                continue
            num = _page_number(page, idx)
            entries = [
                (clean, None, None)
                for p in (page.get("paragraphs") or [])
                if isinstance(p, str) and (clean := p.strip())
            ]
            if entries:
                extracted.append((num, entries))
        return extracted

    pages = artifact.get("pages")
    if not isinstance(pages, list):
        return []
    extracted = []
    plans: dict[int, tuple[list[Any], dict[int, tuple[str, dict[str, Any]]], set[int]]] = {}
    for idx, page in enumerate(pages, 1):
        if isinstance(page, dict):
            blocks = page.get("blocks") or []
            plans[idx] = (blocks, *_figure_caption_plan(blocks))
    figure_refs = _FigureRefs({
        k: (_page_number(pages[k - 1], k), blocks, emit) for k, (blocks, emit, _) in plans.items()
    })
    for idx, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        num = _page_number(page, idx)
        entries = []
        blocks, figure_entries, folded = plans[idx]
        pending: list[str] = []
        pending_meta: dict[str, Any] | None = None
        for index, block in enumerate(blocks):
            if index in folded:
                continue
            if index in figure_entries:
                caption, figure = figure_entries[index]
                if pending:
                    entries.append((unavailable_marker(pending), None, pending_meta))
                    pending, pending_meta = [], None
                labels = sorted(_figure_labels(caption))
                meta = _with_meta(
                    _block_meta(figure), figure_caption=True, figure_label=labels[0] if labels else None
                )
                entries.append((caption, None, meta))
                if label_text := _figure_label_text(figure):
                    entries.append((label_text, None, _with_meta(_block_meta(figure), figure_text=True)))
                continue
            if _is_content_figure(block) and (label_text := _figure_label_text(block)):
                # An uncaptioned figure: its printed labels are still source text.
                if pending:
                    entries.append((unavailable_marker(pending), None, pending_meta))
                    pending, pending_meta = [], None
                entries.append((label_text, None, _with_meta(_block_meta(block), figure_text=True)))
                continue
            formatted, heading = _format_block(block)
            if not formatted and (context := _context_heading(block)) and _body_follows(blocks, index + 1):
                formatted, heading = _format_heading(context, _heading_level(block))
            if not formatted:
                kind = _unavailable_kind(block)
                if kind is not None:
                    if not pending:
                        pending_meta = _block_meta(block)
                    if kind not in pending:
                        pending.append(kind)
                continue
            if pending:
                # One marker per run of consecutive unusable blocks.
                entries.append((unavailable_marker(pending), None, pending_meta))
                pending, pending_meta = [], None
            refs = None if heading else figure_refs.refs(idx, num, index, formatted, _box(block))
            entries.append((formatted, heading, _with_meta(_block_meta(block), figure_refs=refs)))
        if pending:
            entries.append((unavailable_marker(pending), None, pending_meta))
        if entries:
            extracted.append((num, entries))
    return extracted


def canonical_to_markdown(artifact: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Project Canonical JSON into Markdown plus exact per-page/heading character offsets."""
    parts: list[str] = []
    page_ranges: list[dict[str, Any]] = []
    cursor = 0
    for page_num, entries in _extract_pages(artifact):
        if not entries:
            continue
        if parts:
            parts.append("\n\n")
            cursor += 2
        page_start = cursor
        sections: list[dict[str, Any]] = []
        block_entries: list[dict[str, Any]] = []
        for idx, (formatted, heading_title, block_meta) in enumerate(entries):
            if idx > 0:
                parts.append("\n\n")
                cursor += 2
            block_start = cursor
            parts.append(formatted)
            cursor += len(formatted)
            block_end = cursor
            if heading_title:
                sections.append({"start": block_start, "end": block_end, "title": heading_title})
            if block_meta:
                block_entries.append({"start": block_start, "end": block_end, **block_meta})
        page_ranges.append(
            {
                "page": page_num,
                "start": page_start,
                "end": cursor,
                "sections": sections,
                "blocks": block_entries,
            }
        )
    return "".join(parts), page_ranges


def locate_spans_in_page_ranges(
    page_ranges: Sequence[dict[str, Any]],
    spans: Sequence[tuple[int, int]],
    file_type: str = "PDF",
    *,
    include_block: bool = False,
) -> dict[str, Any] | None:
    """Resolve character spans in pre-projected page ranges back to page/slide and section."""
    if not spans or not page_ranges:
        return None
    first = spans[0]
    if len(first) != 2:
        return None
    anchor, span_end = first[0], first[1]
    if type(anchor) is not int or type(span_end) is not int or anchor < 0 or span_end <= anchor:
        return None

    matched: dict[str, Any] | None = None
    for entry in page_ranges:
        if entry["start"] <= anchor < entry["end"] or (
            anchor == entry["end"] and span_end == entry["end"]
        ):
            matched = entry
            break
    if matched is None:
        for entry in page_ranges:
            if max(entry["start"], anchor) < min(entry["end"], span_end):
                matched = entry
                break
    if matched is None and page_ranges[0]["start"] <= anchor <= page_ranges[-1]["end"]:
        for entry in page_ranges:
            if entry["start"] <= anchor:
                matched = entry
            else:
                break
    if matched is None:
        return None

    effective_anchor = max(anchor, matched["start"])
    section: str | None = None
    for entry in page_ranges:
        for sec in entry["sections"]:
            if sec["start"] <= effective_anchor:
                section = sec["title"]

    key = "slide" if file_type == "PPTX" else "page"
    location: dict[str, Any] = {key: matched["page"]}
    if section:
        location["section"] = section
    if include_block:
        matched_blocks = matched.get("blocks") or []
        block_match = next(
            (
                b
                for b in matched_blocks
                if b["start"] <= effective_anchor < b["end"]
                or (effective_anchor == b["end"] and span_end == b["end"])
            ),
            None,
        )
        if block_match is None:
            block_match = next(
                (b for b in matched_blocks if max(b["start"], anchor) < min(b["end"], span_end)),
                None,
            )
        if block_match is not None:
            if "block_id" in block_match:
                location["block_id"] = block_match["block_id"]
            if "bbox" in block_match:
                location["bbox"] = block_match["bbox"]
    return location


def locate_spans_in_canonical(
    artifact: dict[str, Any],
    spans: Sequence[tuple[int, int]],
    file_type: str = "PDF",
    *,
    include_block: bool = False,
) -> dict[str, Any] | None:
    """Resolve character spans in projected Markdown back to page/slide and section."""
    if not spans:
        return None
    _, page_ranges = canonical_to_markdown(artifact)
    return locate_spans_in_page_ranges(
        page_ranges,
        spans,
        file_type,
        include_block=include_block,
    )


def canonical_tutor_coverage(artifact: dict[str, Any]) -> dict[str, Any]:
    """Compute metadata-only Tutor usability coverage across readable Canonical blocks."""
    total_blocks = 0
    usable_blocks = 0
    held_blocks = 0
    review_approved_blocks = 0
    total_chars = 0
    usable_chars = 0
    held_block_types: dict[str, int] = {}
    held_items: list[dict[str, Any]] = []

    if isinstance(artifact, dict):
        reader_pages = artifact.get("reader_pages")
        if isinstance(reader_pages, list):
            for page in reader_pages:
                if not isinstance(page, dict):
                    continue
                for p in page.get("paragraphs") or []:
                    if isinstance(p, str) and (clean := p.strip()):
                        total_blocks += 1
                        usable_blocks += 1
                        total_chars += len(clean)
                        usable_chars += len(clean)
        elif isinstance(pages := artifact.get("pages"), list):
            for idx, page in enumerate(pages, 1):
                if not isinstance(page, dict):
                    continue
                page_num = _page_number(page, idx)
                for block in page.get("blocks") or []:
                    if (
                        not isinstance(block, dict)
                        or block.get("excluded")
                        or block.get("excluded_from_content")
                        or (block.get("type") or block.get("block_type")) in _SKIPPED_BLOCK_TYPES
                    ):
                        continue
                    text = _raw_block_readable_text(block)
                    if not text:
                        continue
                    total_blocks += 1
                    total_chars += len(text)
                    is_held = _block_is_held(block) or block.get("retrieval_eligible") is False
                    if not is_held:
                        usable_blocks += 1
                        usable_chars += len(text)
                        if block.get("held") and block.get("review_approved") is True:
                            review_approved_blocks += 1
                    else:
                        held_blocks += 1
                        btype = str(block.get("type") or block.get("block_type") or "Text")
                        held_block_types[btype] = held_block_types.get(btype, 0) + 1
                        reasons = [
                            str(r)
                            for r in (block.get("hold_reasons") or ())
                            if isinstance(r, str)
                        ]
                        block_id = block.get("block_id")
                        held_items.append(
                            {
                                "page": page_num,
                                "block_id": block_id if isinstance(block_id, str) else None,
                                "type": btype,
                                "hold_reasons": reasons,
                            }
                        )

    return {
        "total_blocks": total_blocks,
        "usable_blocks": usable_blocks,
        "held_blocks": held_blocks,
        "review_approved_blocks": review_approved_blocks,
        "total_chars": total_chars,
        "usable_chars": usable_chars,
        "usable_ratio": round(usable_chars / total_chars, 4) if total_chars else 0.0,
        "held_block_types": dict(sorted(held_block_types.items())),
        "held_items": held_items,
    }


# Public aliases for the Document review flow (which blocks can be approved).
SKIPPED_BLOCK_TYPES = _SKIPPED_BLOCK_TYPES
raw_block_readable_text = _raw_block_readable_text

__all__ = [
    "PROJECTION_VERSION",
    "UNAVAILABLE_CLOSE",
    "UNAVAILABLE_OPEN",
    "unavailable_marker",
    "SKIPPED_BLOCK_TYPES",
    "canonical_to_markdown",
    "canonical_tutor_coverage",
    "locate_spans_in_canonical",
    "locate_spans_in_page_ranges",
    "raw_block_readable_text",
]
