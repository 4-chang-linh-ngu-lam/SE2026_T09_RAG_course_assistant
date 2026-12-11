"""Authorization-scoped global and chapter-level section overview retrieval.

Selects one representative lead record per authorized section so summarization
and global overview queries (e.g. "Tóm tắt chương 3", "Kiến thức trọng tâm của
tài liệu") cover the whole chapter/document instead of crowding the prompt with
several chunks from a single paragraph.
"""
from __future__ import annotations

import copy
import re
import unicodedata

from ..search.retrieval_plan import anchors as extract_anchors

GLOBAL_SUMMARY_VERSION = "idp-global-section-summary-1"

_GLOBAL_SUMMARY_CUE = re.compile(
    r"\b(?:tom\s+tat|tong\s+hop|tong\s+quan|kien\s+thuc\s+trong\s+tam|"
    r"noi\s+dung\s+chinh|chu\s+de\s+chinh|cac\s+muc\s+chinh|"
    r"toan\s+khoa|toan\s+bo\s+(?:tai\s+lieu|chuong\s+trinh|cac\s+bai)|"
    r"tat\s+ca\s+(?:cac\s+)?(?:tai\s+lieu|chuong|bai)|"
    r"summarize|summary\s+of|overview\s+of|main\s+topics|key\s+points|"
    r"across\s+all\s+(?:documents|chapters|lessons))\b",
    re.IGNORECASE,
)
_CHAPTER_ANCHOR = re.compile(
    r"\b(?:chuong|bai|phan|muc|chapter|unit|section)\s+(\d+(?:\.\d+)*)\b",
    re.IGNORECASE,
)


def _fold(text: str) -> str:
    folded = "".join(
        ch for ch in unicodedata.normalize("NFD", text.casefold())
        if unicodedata.category(ch) != "Mn"
    )
    return folded.replace("đ", "d")


def is_global_summary_query(query: str) -> bool:
    """Return True when the query asks for a chapter- or document-wide summary."""
    if not isinstance(query, str) or not query.strip():
        return False
    return bool(_GLOBAL_SUMMARY_CUE.search(_fold(query)))


def _section_matches_anchor(section_path, query_folded: str, query_anchors: set) -> bool:
    path_text = " > ".join(section_path) if isinstance(section_path, (list, tuple)) else str(section_path or "")
    path_folded = _fold(path_text)
    if query_anchors and query_anchors & extract_anchors(path_text):
        return True
    for match in _CHAPTER_ANCHOR.finditer(query_folded):
        token = match.group(0)
        if token in path_folded:
            return True
    return False


def _render(items) -> str:
    return "\n\n".join(f"[{item['id']}]\n{item['text']}" for item in items)


def _round_robin_by_source(
    sections: list[tuple[tuple[str, str], dict, bool]],
) -> list[tuple[tuple[str, str], dict, bool]]:
    """Interleave sections across documents so 10-20 documents all get fair coverage."""
    buckets: dict[str, list[tuple[tuple[str, str], dict, bool]]] = {}
    order: list[str] = []
    for row in sections:
        sid = row[0][0]
        if sid not in buckets:
            buckets[sid] = []
            order.append(sid)
        buckets[sid].append(row)
    interleaved: list[tuple[tuple[str, str], dict, bool]] = []
    depth = 0
    while True:
        added = False
        for sid in order:
            if depth < len(buckets[sid]):
                interleaved.append(buckets[sid][depth])
                added = True
        if not added:
            break
        depth += 1
    return interleaved


def build_global_section_context(
    children: dict,
    row_ids: list[str],
    eligible_ids: set[str],
    *,
    query: str,
    counter,
    max_tokens: int,
    max_sections: int = 24,
) -> dict:
    """Pack representative lead chunks across authorized sections and documents.

    Uses round-robin interleaving across documents so cross-document synthesis
    over 10-20 documents covers every authorized document before any single
    document consumes multiple slots.
    """
    query_folded = _fold(query)
    query_anchors = extract_anchors(query)
    has_chapter_filter = bool(query_anchors or _CHAPTER_ANCHOR.search(query_folded))

    sections: list[tuple[tuple[str, str], dict, bool]] = []
    seen_sections: set[tuple[str, str]] = set()
    for cid in row_ids:
        if cid not in eligible_ids:
            continue
        child = children[cid]
        sec_key = (str(child.get("source_id", "")), str(child.get("section_id", cid)))
        if sec_key in seen_sections:
            continue
        seen_sections.add(sec_key)
        matched = (
            _section_matches_anchor(child.get("section_path", ()), query_folded, query_anchors)
            if has_chapter_filter else False
        )
        sections.append((sec_key, child, matched))

    matched_sections = [row for row in sections if row[2]]
    ordered = _round_robin_by_source(matched_sections if matched_sections else sections)
    total_docs = len({row[0][0] for row in ordered})

    selected_items = []
    seed_child_ids = []
    skipped_ids = []
    for _sec_key, child, _matched in ordered[:max_sections]:
        item = {
            "id": child["id"],
            "source_id": child["source_id"],
            "section_id": child.get("section_id", child["id"]),
            "section_path": list(child.get("section_path", ())),
            "text": child["text"],
            "child_ids": [child["id"]],
            "source_spans": copy.deepcopy(child.get("source_spans", [])),
            **({"source_quality_warnings": list(child["source_quality_warnings"])}
               if child.get("source_quality_warnings") else {}),
            **({"assets": copy.deepcopy(child["assets"])}
               if isinstance(child.get("assets"), list) and child["assets"] else {}),
        }
        if counter.count(_render(selected_items + [item])) > max_tokens:
            skipped_ids.append(child["id"])
            continue
        selected_items.append(item)
        seed_child_ids.append(child["id"])

    context_text = _render(selected_items)
    covered_docs = len({item["source_id"] for item in selected_items})
    return {
        "version": GLOBAL_SUMMARY_VERSION,
        "context": context_text,
        "items": selected_items,
        "budget_count": counter.count(context_text),
        "budget_unit": counter.identity["unit"],
        "seed_child_ids": seed_child_ids,
        "skipped_budget_child_ids": skipped_ids,
        "added_context_child_ids": [],
        "mode": "global_section_overview",
        "sections_covered": len(selected_items),
        "sections_total": len(ordered),
        "documents_covered": covered_docs,
        "documents_total": total_docs,
        "chapter_filtered": bool(matched_sections),
        "grants_authorization": False,
    }


__all__ = [
    "GLOBAL_SUMMARY_VERSION",
    "build_global_section_context",
    "is_global_summary_query",
]
