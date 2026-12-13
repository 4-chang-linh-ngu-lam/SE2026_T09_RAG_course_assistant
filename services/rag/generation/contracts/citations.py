"""Quote-enum citations shared by every grounded task.

A citation is ``{"id": "S1", "quote": "<exact source substring>"}``. The grammar
only offers quotes that occur verbatim in that evidence item (via
``source_quote_enums``), and :func:`resolve` maps each accepted quote back to
immutable source spans. Locating a quote is not proof that it supports a claim.
"""
from __future__ import annotations

from ...citations.source_quotes import (
    MAX_QUOTE_CHARS,
    MIN_QUOTE_CHARS,
    SourceBoundSchemaError,
    non_overlapping_sentence_units,
    sentence_unit_enums,
    source_quote_enums,
    unavailable_parts,
)
from ...citations.span_mapping import quote_spans
from .errors import ContractError

__all__ = [
    "SourceBoundSchemaError",
    "citation_array",
    "cite_id_array",
    "quote_enums",
    "quotes_text",
    "resolve",
    "resolve_cite_ids",
    "sentence_id_index",
    "sentence_quote_enums",
]


def quote_enums(evidence) -> dict[str, list[str]]:
    return source_quote_enums(evidence)


def sentence_quote_enums(evidence) -> dict[str, list[str]]:
    return sentence_unit_enums(evidence)


def sentence_id_index(
    evidence, enums: dict[str, list[str]] | None = None
) -> tuple[list[dict], dict[str, tuple[str, str]]]:
    """Build non-overlapping numbered sentence view and ID -> (source_item_id, exact_quote) map.

    Computed on the exact ``evidence`` passed by the pipeline (after any trimming) so IDs
    remain deterministic and every assigned ID resolves to a quote inside ``enums``.
    """
    if not evidence:
        return [], {}
    valid_enums = sentence_quote_enums(evidence) if enums is None else enums
    prompt_items: list[dict] = []
    id_map: dict[str, tuple[str, str]] = {}
    for item in evidence:
        item_id = item["id"]
        allowed = set(valid_enums.get(item_id, ()))
        if not allowed:
            continue
        units = [
            quote
            for quote, _, _ in non_overlapping_sentence_units(item["text"])
            if quote in allowed
        ]
        if not units:
            for candidate in valid_enums.get(item_id, ()):
                if any(ch.isalnum() for ch in candidate) and not any(
                    candidate in chosen or chosen in candidate for chosen in units
                ):
                    units.append(candidate)
        if not units:
            continue
        numbered_lines: list[str] = []
        for idx, quote in enumerate(units, 1):
            sid = f"{item_id}.{idx}"
            id_map[sid] = (item_id, quote)
            numbered_lines.append(f"[{sid}] {quote}")
        entry: dict = {
            "id": item_id,
            "title": item.get("title", ""),
            "sentences": "\n".join(numbered_lines),
        }
        if item.get("source_warnings"):
            entry["source_warnings"] = list(item["source_warnings"])
        if markers := unavailable_parts(item["text"]):
            # Sentence-ID prompts drop raw text; keep the model aware of parts
            # of this passage that exist but could not be read or verified.
            entry["unavailable_parts"] = markers
        prompt_items.append(entry)
    return prompt_items, id_map


def cite_id_array(
    id_map: dict[str, tuple[str, str]], min_items: int = 1, max_items: int = 2
) -> dict:
    return {
        "type": "array",
        "minItems": min_items,
        "maxItems": max_items,
        "items": {"type": "string", "enum": list(id_map)},
    }


def resolve_cite_ids(
    cite_ids,
    evidence,
    enums: dict[str, list[str]],
    id_map: dict[str, tuple[str, str]],
    *,
    min_items: int = 1,
    max_items: int = 2,
) -> list[dict]:
    """Map sentence IDs back to exact ``{id, quote}`` pairs and attach mapped source spans."""
    if not isinstance(cite_ids, list) or not min_items <= len(cite_ids) <= max_items:
        raise ContractError("invalid_citation_count")
    mapped: list[dict] = []
    seen_ids: set[str] = set()
    for raw_id in cite_ids:
        if not isinstance(raw_id, str):
            raise ContractError("invalid_citation_schema")
        clean_id = raw_id.strip()
        if clean_id.startswith("[") and clean_id.endswith("]"):
            clean_id = clean_id[1:-1].strip()
        if clean_id not in id_map:
            raise ContractError("citation_id_not_in_evidence")
        if clean_id in seen_ids:
            continue
        seen_ids.add(clean_id)
        item_id, quote = id_map[clean_id]
        mapped.append({"id": item_id, "quote": quote})
    return resolve(mapped, evidence, enums, min_items=min_items, max_items=max_items)


def citation_array(enums: dict[str, list[str]], min_items: int = 1, max_items: int = 2) -> dict:
    branches = [{"type": "object", "additionalProperties": False, "required": ["id", "quote"],
                 "properties": {"id": {"const": item_id},
                                "quote": {"type": "string", "minLength": MIN_QUOTE_CHARS,
                                          "maxLength": MAX_QUOTE_CHARS, "enum": snippets}}}
                for item_id, snippets in enums.items()]
    return {"type": "array", "minItems": min_items, "maxItems": max_items,
            "items": {"oneOf": branches}}


def resolve(citations, evidence, enums, *, min_items: int = 1, max_items: int = 2) -> list[dict]:
    """Validate citations against the enums and attach mapped source spans.

    Duplicate (id, quote) pairs are collapsed. Raises ``ContractError``.
    """
    by_id = {e["id"]: e for e in evidence}
    if not isinstance(citations, list) or not min_items <= len(citations) <= max_items:
        raise ContractError("invalid_citation_count")
    out, seen = [], set()
    for cite in citations:
        if (not isinstance(cite, dict) or set(cite) != {"id", "quote"}
                or cite["id"] not in by_id or not isinstance(cite["quote"], str)):
            raise ContractError("invalid_citation_schema")
        if cite["quote"] not in enums.get(cite["id"], ()):
            raise ContractError("citation_quote_not_in_source_enum")
        key = (cite["id"], cite["quote"])
        if key in seen:
            continue
        seen.add(key)
        try:
            spans = quote_spans(by_id[cite["id"]], cite["quote"])
        except ValueError as error:
            raise ContractError(str(error)) from None
        out.append({"id": cite["id"], "quote": cite["quote"],
                    "source_id": by_id[cite["id"]]["record"]["source_id"], "source_spans": spans})
    return out


def quotes_text(citations) -> str:
    return "\n".join(c["quote"] for c in citations)
