"""Source-bound quote candidate generation for the staged RAG profile.

It constrains quote strings to
exact substrings of each supplied record; it does not certify that a claim is
supported by its quote.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from .span_mapping import quote_spans

MIN_QUOTE_CHARS = 3
MAX_QUOTE_CHARS = 160
MAX_SNIPPETS = 256
MAX_QUOTED_CHARS = 32_768
MAX_SOURCE_CHARS = 256_000
WINDOW_OVERLAP_CHARS = 32

# PDF and OCR text wraps lines inside sentences, so a single line break does
# not end a sentence; punctuation or a blank line does. Each wrapped line is
# still offered as a clause-level candidate.
_SENTENCE_END = re.compile(r"[.!?;](?=\s)|\n[ \t]*\n+")
_CLAUSE_END = re.compile(r"[,:(—–](?=\s)|\n")
_WORD = re.compile(r"\S+")


class SourceBoundSchemaError(ValueError):
    """The supplied evidence cannot be represented under this schema budget."""


def _trim_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Choose non-whitespace boundaries without modifying the source string."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _ranges(
    text: str,
    start: int,
    end: int,
    delimiter: re.Pattern[str],
    *,
    skip_paren_semicolon: bool = False,
):
    cursor = start
    depth = 0
    scan_pos = start
    for match in delimiter.finditer(text, start, end):
        if skip_paren_semicolon:
            for ch in text[scan_pos:match.start()]:
                if ch == "(":
                    depth += 1
                elif ch == ")" and depth > 0:
                    depth -= 1
            scan_pos = match.start()
            if match.group(0) == ";" and depth > 0:
                continue
        boundary = match.end()
        if cursor < boundary:
            yield cursor, boundary
        cursor = boundary
    if cursor < end:
        yield cursor, end


def _sentence_and_clause_ranges(text: str):
    for raw_start, raw_end in _ranges(
        text, 0, len(text), _SENTENCE_END, skip_paren_semicolon=True
    ):
        start, end = _trim_bounds(text, raw_start, raw_end)
        if start >= end:
            continue
        yield start, end
        # Keep sentence-level candidates when they fit and also offer exact
        # clause candidates. Long sentences receive full-coverage windows.
        for clause_start, clause_end in _ranges(text, start, end, _CLAUSE_END):
            clause_start, clause_end = _trim_bounds(text, clause_start, clause_end)
            if clause_start < clause_end:
                yield clause_start, clause_end


def _window_slices(text: str, start: int, end: int):
    words = [(match.start(), match.end()) for match in _WORD.finditer(text, start, end)]
    if not words:
        return
    index = 0
    while index < len(words):
        window_start = words[index][0]
        if words[index][1] - window_start > MAX_QUOTE_CHARS:
            # An unbroken token cannot be cited under this schema. Preserve
            # the exact windows around it without truncating the token.
            index += 1
            continue
        window_end_index = index
        while (window_end_index + 1 < len(words)
               and words[window_end_index + 1][1] - window_start <= MAX_QUOTE_CHARS):
            window_end_index += 1
        window_end = words[window_end_index][1]
        yield window_start, window_end
        if window_end_index == len(words) - 1:
            break
        next_word_start, next_word_end = words[window_end_index + 1]
        if next_word_end - next_word_start > MAX_QUOTE_CHARS:
            index = window_end_index + 1
            continue

        # Start the next window at a word boundary close to the overlap target.
        # Advancing by at least one word guarantees progress for dense text.
        target = window_end - WINDOW_OVERLAP_CHARS
        next_index = index + 1
        while next_index + 1 <= window_end_index and words[next_index + 1][0] <= target:
            next_index += 1
        index = next_index


def _record_text(item: Mapping) -> tuple[str, str]:
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id:
        raise SourceBoundSchemaError("evidence_id_must_be_a_nonempty_string")
    record = item.get("record")
    text = record.get("text") if isinstance(record, Mapping) else item.get("text")
    if not isinstance(text, str):
        raise SourceBoundSchemaError(f"evidence_record_text_missing:{item_id}")
    if "text" in item and item["text"] != text:
        raise SourceBoundSchemaError(f"evidence_text_mismatch:{item_id}")
    return item_id, text


def _snippets_with_ranges(text: str) -> list[tuple[str, int, int]]:
    snippets: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for segment_start, segment_end in _sentence_and_clause_ranges(text):
        if segment_end - segment_start <= MAX_QUOTE_CHARS:
            slices = [(segment_start, segment_end)]
        else:
            slices = _window_slices(text, segment_start, segment_end)
        for start, end in slices:
            quote = text[start:end]
            if not MIN_QUOTE_CHARS <= len(quote) <= MAX_QUOTE_CHARS:
                continue
            if quote not in seen:
                seen.add(quote)
                snippets.append((quote, start, end))
                if len(snippets) > MAX_SNIPPETS:
                    raise SourceBoundSchemaError("snippet_budget_exceeded")
    # Formula and list fragments can consist entirely of short lines. Offer
    # the exact multiline text if it fits, rather than rewriting its spacing.
    if not snippets:
        start, end = _trim_bounds(text, 0, len(text))
        quote = text[start:end]
        if MIN_QUOTE_CHARS <= len(quote) <= MAX_QUOTE_CHARS:
            snippets.append((quote, start, end))
    return snippets


def _snippets_for(text: str) -> list[str]:
    return [quote for quote, _, _ in _snippets_with_ranges(text)]


def non_overlapping_sentence_units(text: str) -> list[tuple[str, int, int]]:
    """Return non-overlapping sentence/window units that are subsets of _snippets_with_ranges.

    Long sentences (> MAX_QUOTE_CHARS) use the exact same _window_slices as _snippets_with_ranges.
    Sub-clause splits are omitted to prevent duplicated text in sentence-ID prompts.
    """
    units: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for raw_start, raw_end in _ranges(
        text, 0, len(text), _SENTENCE_END, skip_paren_semicolon=True
    ):
        start, end = _trim_bounds(text, raw_start, raw_end)
        if start >= end:
            continue
        if end - start <= MAX_QUOTE_CHARS:
            slices = [(start, end)]
        else:
            slices = _window_slices(text, start, end)
        for s_start, s_end in slices:
            quote = text[s_start:s_end]
            if not MIN_QUOTE_CHARS <= len(quote) <= MAX_QUOTE_CHARS:
                continue
            if not any(ch.isalnum() for ch in quote):
                continue
            if quote not in seen:
                seen.add(quote)
                units.append((quote, s_start, s_end))
    if not units:
        start, end = _trim_bounds(text, 0, len(text))
        quote = text[start:end]
        if MIN_QUOTE_CHARS <= len(quote) <= MAX_QUOTE_CHARS and any(ch.isalnum() for ch in quote):
            units.append((quote, start, end))
    return units


def _validate_record_spans(text: str, item: Mapping) -> list[dict]:
    spans = item.get("source_spans")
    if not isinstance(spans, (list, tuple)) or not isinstance(item.get("source_id"), str) or not item["source_id"]:
        raise ValueError("invalid_evidence_source_spans")
    previous_end = 0
    valid = []
    for span in spans:
        a, b, sa, sb = (
            span.get(k) if isinstance(span, dict) else None
            for k in ("start", "end", "source_start", "source_end")
        )
        if (
            any(type(v) is not int for v in (a, b, sa, sb))
            or not previous_end <= a < b <= len(text)
            or not 0 <= sa < sb
            or b - a != sb - sa
        ):
            raise ValueError("invalid_evidence_source_spans")
        previous_end = b
        valid.append(span)
    return valid


def _span_covers_range(text: str, spans: list[dict], start: int, end: int) -> bool:
    cursor, mapped = start, False
    for span in spans:
        a = max(start, span["start"])
        b = min(end, span["end"])
        if a >= b:
            continue
        if text[cursor:a].strip():
            return False
        mapped = True
        cursor = b
    return mapped and not text[cursor:end].strip()


def source_quote_enums(evidence) -> dict[str, list[str]]:
    """Return bounded source-exact quote candidates keyed by provided source ID."""
    if not isinstance(evidence, (list, tuple)) or not evidence:
        raise SourceBoundSchemaError("evidence_records_required")

    total_source_chars = 0
    total_snippets = 0
    total_quoted_chars = 0
    seen_ids = set()
    quotes_by_id = {}
    for item in evidence:
        if not isinstance(item, Mapping):
            raise SourceBoundSchemaError("evidence_record_must_be_an_object")
        item_id, source_text = _record_text(item)
        if item_id in seen_ids:
            raise SourceBoundSchemaError(f"duplicate_evidence_id:{item_id}")
        seen_ids.add(item_id)
        total_source_chars += len(source_text)
        if total_source_chars > MAX_SOURCE_CHARS:
            raise SourceBoundSchemaError("source_work_budget_exceeded")

        snippet_ranges = _snippets_with_ranges(source_text)
        record = item.get("record")
        if isinstance(record, Mapping) and "source_spans" in record:
            try:
                valid_spans = _validate_record_spans(source_text, record)
            except ValueError:
                snippets = []
            else:
                mapped_snippets = []
                for quote, q_start, q_end in snippet_ranges:
                    if _span_covers_range(source_text, valid_spans, q_start, q_end):
                        mapped_snippets.append(quote)
                        continue
                    try:
                        quote_spans({"text": source_text, "record": record}, quote)
                    except ValueError:
                        continue
                    mapped_snippets.append(quote)
                snippets = mapped_snippets
        else:
            snippets = [quote for quote, _, _ in snippet_ranges]
        if not snippets:
            continue
        total_snippets += len(snippets)
        total_quoted_chars += sum(map(len, snippets))
        if total_snippets > MAX_SNIPPETS:
            raise SourceBoundSchemaError("snippet_budget_exceeded")
        if total_quoted_chars > MAX_QUOTED_CHARS:
            raise SourceBoundSchemaError("quoted_character_budget_exceeded")
        quotes_by_id[item_id] = snippets
    if not quotes_by_id:
        raise SourceBoundSchemaError("no_eligible_quote_snippet")
    return quotes_by_id


def source_bound_schema(evidence):
    """Return a focused answer schema binding every quote enum to its source ID.

    Each enum value is an exact 3–160 character substring of that source's
    record text. All sentence/clause slices and overlapping long-text windows
    must fit the explicit caps. Items without an eligible quote are excluded
    from citation branches. If no item is quotable, the schema cannot answer.
    """
    quotes_by_id = source_quote_enums(evidence)
    branches = [
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "quote"],
            "properties": {
                "id": {"const": item_id},
                "quote": {"type": "string", "minLength": MIN_QUOTE_CHARS,
                          "maxLength": MAX_QUOTE_CHARS, "enum": snippets},
            },
        }
        for item_id, snippets in quotes_by_id.items()
    ]

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["status", "claims"],
        "properties": {
            "status": {"type": "string", "enum": ["answered", "insufficient_evidence"]},
            "claims": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "evidence"],
                    "properties": {
                        "text": {"type": "string", "minLength": 1, "maxLength": 1600},
                        "evidence": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 2,
                            "items": {"oneOf": branches},
                        },
                    },
                },
            },
        },
    }
