"""Role-aware, authorization-scoped global and chapter-level section summary selection.

Adapted for Lumi's multi-corpus ``(ActiveGrant, TextRetriever)`` architecture:
- Excludes concrete exercise/solution summary requests ("tóm tắt đề bài câu 2").
- Picks representative chunks per section by educational role (summary/definition/
  theorem/formula/"Ghi nhớ" over opening warm-up activities), using the shared
  hard structural anchor parser (`Chương / Bài / Trang / Câu / Mục / Phần`).
- Interleaves sections round-robin across authorized documents and preserves
  original text, ``source_spans``, and ``page`` for ``[S1.1]`` citations.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from collections.abc import Sequence

from ..search.retrieval_plan import extract_structural_anchors

GLOBAL_SUMMARY_VERSION = "idp-global-section-summary-2"

_GLOBAL_SUMMARY_CUE = re.compile(
    r"\b(?:tom\s+tat|tong\s+hop|tong\s+quan|kien\s+thuc\s+trong\s+tam|"
    r"noi\s+dung\s+chinh|chu\s+de\s+chinh|cac\s+muc\s+chinh|"
    r"toan\s+khoa|toan\s+bo\s+(?:tai\s+lieu|chuong\s+trinh|cac\s+bai)|"
    r"tat\s+ca\s+(?:cac\s+)?(?:tai\s+lieu|chuong|bai)|"
    r"summarize|summary\s+of|overview\s+of|main\s+topics|key\s+points|"
    r"across\s+all\s+(?:documents|chapters|lessons))\b",
    re.IGNORECASE,
)

_EXERCISE_SUMMARY_EXCLUSION = re.compile(
    r"\b(?:tom\s+tat\s+(?:de\s+bai|bai\s+tap|cau\s+\d+|loi\s+giai|cach\s+giai|vi\s+du)|"
    r"summarize\s+(?:the\s+)?(?:problem|exercise|solution|question))\b",
    re.IGNORECASE,
)
_CONCRETE_SOLVE_EXCLUSION = re.compile(
    r"(?:=|\b(?:tinh|giai|chung\s+minh)\b.{0,40}\d)",
    re.IGNORECASE,
)

_SUMMARY_STOPWORDS = frozenset(
    {
        "tom", "tat", "tong", "hop", "quan", "kien", "thuc", "trong", "tam",
        "noi", "dung", "chinh", "chu", "de", "cac", "muc", "toan", "khoa",
        "bo", "tai", "lieu", "chuong", "trinh", "bai", "hoc", "cua", "ve",
        "la", "gi", "hay", "cho", "em", "toi", "minh", "biet", "liet", "ke",
        "nhung", "diem", "nay", "do", "va", "voi", "theo", "khai",
        "quat", "nhin", "chung", "lop", "summarize", "summary", "overview", "main",
        "topics", "key", "points", "all", "documents", "chapters", "lessons",
        "of", "the", "in", "and", "for", "about", "what", "are",
    }
)

_TIER0_UNIT_KINDS = frozenset(
    {
        "summary",
        "key_points",
        "definition",
        "theorem",
        "formula",
        "property",
        "rule",
        "corollary",
        "lemma",
        "statement",
    }
)
_TIER3_UNIT_KINDS = frozenset({"exercise", "question", "problem"})
_TIER2_UNIT_KINDS = frozenset({"example", "activity", "warmup"})

_TIER0_LEAD_RE = re.compile(
    r"(?:ghi\s+nho|tom\s+tat|kien\s+thuc\s+trong\s+tam|dinh\s+nghia|dinh\s+ly|dinh\s+li|"
    r"cong\s+thuc|quy\s+tac|tinh\s+chat|he\s+qua)",
    re.IGNORECASE,
)
_TIER3_LEAD_RE = re.compile(
    r"^\s*(?:bai\s+tap|luyen\s+tap|van\s+dung|cau\s+hoi\s+on\s+tap)\b",
    re.IGNORECASE,
)
_TIER2_LEAD_RE = re.compile(
    r"^\s*(?:hoat\s+dong\s+khoi\s+dong|khoi\s+dong|mo\s+dau|em\s+co\s+biet|vi\s+du)\b",
    re.IGNORECASE,
)


def _fold(text: str) -> str:
    folded = "".join(
        ch for ch in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(ch) != "Mn"
    )
    return folded.replace("đ", "d")


def _topic_tokens(query_folded: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", query_folded)
        if len(tok) >= 2 and tok not in _SUMMARY_STOPWORDS and not tok.isdigit()
    }


def is_global_summary_query(query: str) -> bool:
    """Return True when the query asks for a chapter-, lesson-, or corpus-wide summary."""
    if not isinstance(query, str) or not query.strip():
        return False
    folded = _fold(query)
    if not _GLOBAL_SUMMARY_CUE.search(folded):
        return False
    if _EXERCISE_SUMMARY_EXCLUSION.search(folded):
        return False
    return not _CONCRETE_SOLVE_EXCLUSION.search(folded)


def chunk_summary_priority(chunk: dict) -> int:
    """Rank chunks within a section by educational role (0=highest conceptual/summary)."""
    unit_kind = str(chunk.get("unit_kind") or "").strip().casefold()
    if unit_kind in _TIER0_UNIT_KINDS:
        return 0
    if unit_kind in _TIER3_UNIT_KINDS:
        return 3
    if unit_kind in _TIER2_UNIT_KINDS:
        return 2

    sp = chunk.get("section_path") or ()
    heading = " ".join(str(x) for x in sp if x) if isinstance(sp, (list, tuple)) else str(sp)
    lead = str(chunk.get("text") or "")[:160]
    folded_lead = _fold(f"{heading}\n{lead}")
    folded_body_start = _fold(lead)

    if _TIER0_LEAD_RE.search(folded_lead):
        return 0
    if _TIER3_LEAD_RE.search(folded_body_start):
        return 3
    if _TIER2_LEAD_RE.search(folded_body_start):
        return 2
    return 1


def _round_robin_by_source(sections: list[dict]) -> list[dict]:
    """Interleave sections round-robin across documents for balanced multi-document coverage."""
    buckets: dict[str, list[dict]] = {}
    order: list[str] = []
    for entry in sections:
        sid = entry["source_id"]
        if sid not in buckets:
            buckets[sid] = []
            order.append(sid)
        buckets[sid].append(entry)

    interleaved: list[dict] = []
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


def _chunk_page_strings(chunk: dict) -> set[str]:
    pages: set[str] = set()
    raw_page = chunk.get("page")
    if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page > 0:
        pages.add(str(raw_page))
    for span in chunk.get("source_spans") or ():
        if isinstance(span, dict):
            sp_page = span.get("page")
            if isinstance(sp_page, int) and not isinstance(sp_page, bool) and sp_page > 0:
                pages.add(str(sp_page))
    return pages


def _section_matches_anchors(section_entry: dict, query_anchors: dict) -> bool:
    chunk = section_entry["chunk"]
    sp = chunk.get("section_path") or ()
    path_str = " > ".join(str(x) for x in sp if x) if isinstance(sp, (list, tuple)) else str(sp)
    lead_str = str(chunk.get("text") or "")[:200]
    sec_anchors = extract_structural_anchors(f"{path_str}\n{lead_str}", accept_unaccented=True)
    sec_pages = sec_anchors["pages"] | _chunk_page_strings(chunk)

    chapters = query_anchors["chapters"]
    lessons = query_anchors["lessons"]
    pages = query_anchors["pages"]
    sections = query_anchors["sections"]

    if chapters and not (chapters & sec_anchors["chapters"]):
        return False
    if lessons and not (lessons & sec_anchors["lessons"]):
        return False
    if pages and not (pages & sec_pages):
        return False
    if not (chapters or lessons or pages) and sections and not (sections & sec_anchors["sections"]):
        return False
    return bool(chapters or lessons or pages or sections)


def _format_summary_record(chunk: dict, source_id: str, document_name: str) -> dict:
    cid = str(chunk.get("id") or "")
    sp = chunk.get("section_path") or ()
    section_path = list(sp) if isinstance(sp, (list, tuple)) else ([str(sp)] if sp else [])
    rec = {
        "id": cid,
        "source_id": source_id,
        "section_id": str(chunk.get("section_id") or cid),
        "section_path": section_path,
        "text": str(chunk.get("text") or ""),
        "source_spans": copy.deepcopy(list(chunk.get("source_spans") or ())),
        "document_name": str(chunk.get("document_name") or document_name),
        "child_ids": list(chunk.get("child_ids") or ([cid] if cid else [])),
        "_retrieval_arms": ["global_summary"],
    }
    if "page" in chunk and chunk["page"] is not None:
        rec["page"] = chunk["page"]
    if chunk.get("unit_kind"):
        rec["unit_kind"] = chunk["unit_kind"]
    if chunk.get("source_quality_warnings"):
        rec["source_quality_warnings"] = list(chunk["source_quality_warnings"])
    elif chunk.get("quality_warnings"):
        rec["source_quality_warnings"] = list(chunk["quality_warnings"])
    return rec


def select_global_summary_records(
    sources: Sequence[tuple[str, str, Sequence[dict]]],
    *,
    query: str,
    max_records: int = 10,
) -> dict:
    """Select role-prioritized, round-robin section summaries across authorized documents."""
    if max_records < 1:
        raise ValueError("max_records must be positive")
    query_folded = _fold(query)
    query_anchors = extract_structural_anchors(query, accept_unaccented=True)
    has_hard_filter = bool(
        query_anchors["chapters"]
        or query_anchors["lessons"]
        or query_anchors["pages"]
        or query_anchors["sections"]
    )

    section_groups: dict[tuple[str, str], dict] = {}
    group_order: list[tuple[str, str]] = []
    for source_id, document_name, chunks in sources:
        for idx, chunk in enumerate(chunks):
            if not isinstance(chunk, dict):
                continue
            text = str(chunk.get("text") or "").strip()
            if not text:
                continue
            sec_id = chunk.get("section_id")
            if sec_id:
                sec_token = str(sec_id)
            else:
                sp = chunk.get("section_path") or ()
                sec_token = (
                    " > ".join(str(x) for x in sp if x)
                    if isinstance(sp, (list, tuple)) and sp
                    else str(chunk.get("id") or idx)
                )
            sec_key = (str(source_id), sec_token)
            prio = chunk_summary_priority(chunk)
            existing = section_groups.get(sec_key)
            if existing is None:
                entry = {
                    "source_id": str(source_id),
                    "document_name": str(chunk.get("document_name") or document_name or source_id),
                    "sec_key": sec_key,
                    "chunk": chunk,
                    "priority": prio,
                    "first_idx": idx,
                    "all_chunks": [chunk],
                }
                section_groups[sec_key] = entry
                group_order.append(sec_key)
            else:
                existing["all_chunks"].append(chunk)
                if prio < existing["priority"]:
                    existing["chunk"] = chunk
                    existing["priority"] = prio

    sections = [section_groups[k] for k in group_order]
    matched_sections = [
        entry for entry in sections if has_hard_filter and _section_matches_anchors(entry, query_anchors)
    ]

    ambiguous_docs: list[str] = []
    if query_anchors["chapters"] and matched_sections:
        seen_names: list[str] = []
        seen_sids: set[str] = set()
        for entry in matched_sections:
            if entry["source_id"] not in seen_sids:
                seen_sids.add(entry["source_id"])
                seen_names.append(entry["document_name"])
        if len(seen_sids) >= 2:
            ambiguous_docs = seen_names

    topic_filtered = False
    if matched_sections:
        ordered = _round_robin_by_source(matched_sections)
    else:
        q_topics = _topic_tokens(query_folded)
        if q_topics:
            scored: list[tuple[int, int, dict]] = []
            for idx, entry in enumerate(sections):
                chunk = entry["chunk"]
                sp = chunk.get("section_path") or ()
                path_str = " ".join(str(x) for x in sp if x) if isinstance(sp, (list, tuple)) else str(sp)
                path_toks = set(re.findall(r"[a-z0-9]+", _fold(path_str)))
                body_toks = set(re.findall(r"[a-z0-9]+", _fold(str(chunk.get("text") or ""))))
                score = 2 * len(q_topics & path_toks) + len(q_topics & body_toks)
                if score > 0:
                    scored.append((score, idx, entry))
            if scored:
                scored.sort(key=lambda r: (-r[0], r[1]))
                top_entries = [row[2] for row in scored]
                top_keys = {entry["sec_key"] for entry in top_entries}
                rest = [
                    entry for entry in _round_robin_by_source(sections) if entry["sec_key"] not in top_keys
                ]
                ordered = _round_robin_by_source(top_entries) + rest
                topic_filtered = True
            else:
                ordered = _round_robin_by_source(sections)
        else:
            ordered = _round_robin_by_source(sections)

    total_docs = len({entry["source_id"] for entry in ordered})
    selected = [
        _format_summary_record(entry["chunk"], entry["source_id"], entry["document_name"])
        for entry in ordered[:max_records]
    ]
    covered_docs = len({rec["source_id"] for rec in selected})

    return {
        "version": GLOBAL_SUMMARY_VERSION,
        "records": selected,
        "sections_covered": len(selected),
        "sections_total": len(ordered),
        "documents_covered": covered_docs,
        "documents_total": total_docs,
        "chapter_filtered": bool(matched_sections),
        "topic_filtered": topic_filtered,
        "ambiguous_chapter_docs": ambiguous_docs,
    }


__all__ = [
    "GLOBAL_SUMMARY_VERSION",
    "chunk_summary_priority",
    "is_global_summary_query",
    "select_global_summary_records",
]
