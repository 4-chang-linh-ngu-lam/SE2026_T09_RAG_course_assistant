"""Canonical JSON to Markdown projection and character-span page/section locator.

The single implementation shared by the AI index builder/Tutor (``rag.indexing.canonical_text``)
and the Document service span locator (``app.modules.versions.projection``). Both load this
file by path, so it must stay standard-library only and import nothing from ``idp``: any
drift between the two sides would move citations to the wrong page or section.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from collections.abc import Sequence
from typing import Any

# Bump when the projected text can change: AI corpora built from an older
# projection are stale (their spans no longer match the Document locator).
PROJECTION_VERSION = "idp-canonical-projection-2"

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


def _raw_block_readable_text(block: dict[str, Any]) -> str:
    structured = _structured_markdown(block)
    if structured:
        return structured
    raw = block.get("text") or block.get("markdown") or ""
    return raw.strip() if isinstance(raw, str) else ""


def _block_text(block: dict[str, Any], *, include_held: bool = False) -> str:
    if (
        not isinstance(block, dict)
        or block.get("excluded")
        or block.get("excluded_from_content")
        or (not include_held and _block_is_held(block))
        or (not include_held and block.get("retrieval_eligible") is False)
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


def _format_block(block: dict[str, Any], *, include_held: bool = False) -> tuple[str, str | None]:
    text = _block_text(block, include_held=include_held)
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


def _extract_pages(
    artifact: dict[str, Any],
    *,
    include_held: bool = False,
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
    for idx, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        num = _page_number(page, idx)
        entries = []
        blocks = page.get("blocks") or []
        pending: list[str] = []
        pending_meta: dict[str, Any] | None = None
        for index, block in enumerate(blocks):
            formatted, heading = _format_block(block, include_held=include_held)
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
            entries.append((formatted, heading, _block_meta(block)))
        if pending:
            entries.append((unavailable_marker(pending), None, pending_meta))
        if entries:
            extracted.append((num, entries))
    return extracted


def canonical_to_markdown(
    artifact: dict[str, Any],
    *,
    include_held: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Project Canonical JSON into Markdown plus exact per-page/heading character offsets."""
    parts: list[str] = []
    page_ranges: list[dict[str, Any]] = []
    cursor = 0
    for page_num, entries in _extract_pages(artifact, include_held=include_held):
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
