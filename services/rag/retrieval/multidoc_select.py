"""Sentence-level multi-document evidence selector for Select-then-Synthesize (>= 6 documents)."""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ..citations.source_quotes import (
    SourceBoundSchemaError,
    non_overlapping_sentence_units,
    sentence_unit_enums,
)
from ..generation.contracts.evidence import slice_record
from ..search.retrieval_lexical import accent_fold
from ..search.retrieval_plan import extract_structural_anchors
from .multihop import is_exercise_query, query_anchor_terms

DEFAULT_MIN_DOCS = 6
DEFAULT_MAX_DOCS = 12
MAX_SENTENCES_PER_DOC = 3
MAX_RERANK_SENTENCE_PAIRS = 160
DEFAULT_MAX_TOTAL_CHARS = 12_000

_EXPLICIT_CROSS_DOC_RE = re.compile(
    r"\b(?:xuyen\s+suot|cac\s+tai\s+lieu|tat\s+ca\s+(?:cac\s+)?tai\s+lieu|"
    r"nhieu\s+tai\s+lieu|toan\s+bo\s+(?:cac\s+)?tai\s+lieu|giua\s+cac|"
    r"so\s+sanh\s+(?:cac|tat\s+ca|nhung)|across\s+documents|all\s+documents)\b",
    re.IGNORECASE,
)
_MULTIDOC_CUE_RE = re.compile(
    r"\b(?:tong\s+hop|he\s+thong\s+hoa|xuyen\s+suot|"
    r"tat\s+ca\s+(?:cac\s+)?tai\s+lieu|cac\s+tai\s+lieu|nhieu\s+tai\s+lieu|"
    r"toan\s+bo|khai\s+quat|tong\s+quan|on\s+tap|kien\s+thuc\s+trong\s+tam|"
    r"doi\s+chieu|mau\s+thuan|diem\s+chung|"
    r"so\s+sanh\s+(?:cac|tat\s+ca|nhung)|"
    r"tom\s+tat\s+(?:toan\s+bo|tat\s+ca|cac|kien\s+thuc|noi\s+dung|chuong\s+trinh|hoc\s+k[iy])|"
    r"synthesize|summarize\s+all|across\s+documents|overview)\b",
    re.IGNORECASE,
)
_ROLE_CUE_RE = re.compile(
    r"(?:=|\b(?:ghi\s+nho|dinh\s+nghia|dinh\s+l[iy]|cong\s+thuc|tom\s+tat|"
    r"quy\s+tac|nguyen\s+ly|ket\s+luan|tinh\s+chat|dieu\s+kien)\b)",
    re.IGNORECASE,
)
_META_SYNTHESIS_WORDS = frozenset({
    "tong", "hop", "he", "thong", "xuyen", "suot", "toan", "khai", "quat", "quan",
    "tap", "kien", "thuc", "trong", "tam", "doi", "chieu", "mau", "thuan", "chung",
    "noi", "dung", "chuong", "trinh", "hoc", "ky", "ki", "lop", "tat", "nhieu",
    "synthesize", "summarize", "all", "across", "documents", "overview", "quy", "dinh",
})


@dataclass(frozen=True)
class _SentenceCandidate:
    doc_idx: int
    rec_idx: int
    sent_idx: int
    quote: str
    chunk_dense: float


def is_multidoc_synthesis_query(
    query: str,
    *,
    authorized_doc_count: int,
    min_docs: int = DEFAULT_MIN_DOCS,
) -> bool:
    """Return True when a multi-document class should use Select-then-Synthesize."""
    if authorized_doc_count < min_docs or not isinstance(query, str) or not query.strip():
        return False
    if is_exercise_query(query):
        return False
    folded = accent_fold(query)
    if not _MULTIDOC_CUE_RE.search(folded):
        return False
    explicit_cross_doc = bool(_EXPLICIT_CROSS_DOC_RE.search(folded))
    anchors = extract_structural_anchors(query)
    if (anchors["pages"] or anchors["exercises"]) and not explicit_cross_doc:
        return False
    return not ((anchors["chapters"] or anchors["lessons"]) and not explicit_cross_doc)


def _lexical_sentence_score(
    query_terms: set[str],
    sentence_text: str,
    *,
    chunk_dense: float = 0.0,
) -> float:
    """Score one sentence for relevance without modifying source text."""
    sent_terms = query_anchor_terms(sentence_text)
    if not sent_terms:
        return 0.0
    topic_terms = query_terms - _META_SYNTHESIS_WORDS
    active_terms = topic_terms if topic_terms else query_terms
    overlap = (len(active_terms & sent_terms) / len(active_terms)) if active_terms else 0.0
    dense_bonus = 0.35 * max(0.0, float(chunk_dense))
    has_role = bool(_ROLE_CUE_RE.search(accent_fold(sentence_text)))
    if topic_terms:
        role_bonus = 0.10 if (has_role and (overlap > 0.0 or dense_bonus >= 0.12)) else (0.04 if has_role else 0.0)
    else:
        role_bonus = 0.12 if has_role else 0.0
    return overlap + dense_bonus + role_bonus


def _extract_units(text: str) -> list[tuple[str, int, int]]:
    units = non_overlapping_sentence_units(text)
    if units:
        return units
    stripped = text.strip()
    if not stripped:
        return []
    start = text.find(stripped)
    return [(stripped, start, start + len(stripped))]


def _merge_windows(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    sorted_iv = sorted(intervals)
    merged: list[tuple[int, int]] = [sorted_iv[0]]
    for start, end in sorted_iv[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 8:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _safe_slice(record: dict, start: int, end: int, doc_name: str) -> dict:
    fallback = {**record, "document_name": record.get("document_name") or doc_name}
    if start <= 0 and end >= len(record.get("text", "")):
        return fallback
    try:
        sliced = slice_record(record, start, end)
    except (ValueError, KeyError, TypeError):
        return fallback
    if not sliced.get("source_spans") or not sliced.get("text", "").strip():
        return fallback
    try:
        sentence_unit_enums(
            [{"id": "S1", "text": sliced["text"], "record": sliced}]
        )
    except (SourceBoundSchemaError, ValueError):
        return fallback
    sliced["document_name"] = sliced.get("document_name") or doc_name
    return sliced


def select_multidoc_evidence(
    query: str,
    per_doc_candidates: Sequence[Mapping],
    *,
    total_documents: int | None = None,
    score_sentences_fn: Callable[[str, list[str]], list[float] | None] | None = None,
    max_docs: int = DEFAULT_MAX_DOCS,
    sentences_per_doc: int = MAX_SENTENCES_PER_DOC,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
    min_lexical_score: float = 0.08,
    min_rerank_score: float = 0.05,
) -> dict:
    """Select immutable ±1 sentence windows across documents while filtering irrelevant ones."""
    unique_docs: list[dict] = []
    seen_sids: set[str] = set()
    for item in per_doc_candidates:
        if not isinstance(item, Mapping):
            continue
        sid = str(item.get("source_id") or "").strip()
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        recs = [
            dict(r)
            for r in (item.get("records") or ())[:3]
            if isinstance(r, Mapping) and isinstance(r.get("text"), str) and r["text"].strip()
        ]
        doc_name = str(item.get("document_name") or sid).strip() or sid
        unique_docs.append({"source_id": sid, "document_name": doc_name, "records": recs})

    total_docs = total_documents if total_documents is not None else len(unique_docs)
    considered = unique_docs[: max(1, max_docs)]
    truncated = total_docs > len(considered)

    per_doc_cap = max(3, MAX_RERANK_SENTENCE_PAIRS // max(1, len(considered)))
    doc_record_units: dict[tuple[int, int], list[tuple[str, int, int]]] = {}
    candidates: list[_SentenceCandidate] = []
    for doc_idx, doc in enumerate(considered):
        doc_sent_count = 0
        for rec_idx, rec in enumerate(doc["records"]):
            units = _extract_units(rec["text"])
            if not units:
                continue
            doc_record_units[(doc_idx, rec_idx)] = units
            raw_dense = rec.get("_dense_score")
            chunk_dense = (
                float(raw_dense)
                if isinstance(raw_dense, (int, float))
                and not isinstance(raw_dense, bool)
                and math.isfinite(float(raw_dense))
                else 0.0
            )
            for sent_idx, (quote, _s, _e) in enumerate(units):
                if doc_sent_count >= per_doc_cap or len(candidates) >= MAX_RERANK_SENTENCE_PAIRS:
                    break
                candidates.append(
                    _SentenceCandidate(
                        doc_idx=doc_idx,
                        rec_idx=rec_idx,
                        sent_idx=sent_idx,
                        quote=quote,
                        chunk_dense=chunk_dense,
                    )
                )
                doc_sent_count += 1
            if doc_sent_count >= per_doc_cap or len(candidates) >= MAX_RERANK_SENTENCE_PAIRS:
                break

    scoring_mode = "lexical_dense"
    scores: list[float] = []
    if score_sentences_fn is not None and candidates:
        try:
            raw_scores = score_sentences_fn(query, [c.quote for c in candidates])
        except Exception:  # noqa: BLE001 - reranker failures degrade cleanly to lexical+dense scoring
            raw_scores = None
        if (
            isinstance(raw_scores, (list, tuple))
            and len(raw_scores) == len(candidates)
            and all(
                isinstance(s, (int, float))
                and not isinstance(s, bool)
                and math.isfinite(float(s))
                for s in raw_scores
            )
        ):
            scores = [float(s) for s in raw_scores]
            scoring_mode = "cross_encoder"

    if not scores:
        q_terms = query_anchor_terms(query)
        scores = [
            _lexical_sentence_score(q_terms, c.quote, chunk_dense=c.chunk_dense)
            for c in candidates
        ]
        scoring_mode = "lexical_dense"

    threshold = min_rerank_score if scoring_mode == "cross_encoder" else min_lexical_score
    by_doc: dict[int, list[tuple[float, _SentenceCandidate]]] = {i: [] for i in range(len(considered))}
    for cand, sc in zip(candidates, scores):
        by_doc[cand.doc_idx].append((sc, cand))

    per_doc_slices: list[list[dict]] = []
    selected_docs: list[dict] = []
    not_relevant_docs: list[dict] = []
    for doc_idx, doc in enumerate(considered):
        scored_cands = by_doc.get(doc_idx) or []
        if not scored_cands:
            not_relevant_docs.append(
                {"source_id": doc["source_id"], "document_name": doc["document_name"]}
            )
            continue
        best_score = max(sc for sc, _ in scored_cands)
        best_dense = max(c.chunk_dense for _, c in scored_cands)
        relevant = (best_score >= threshold) or (
            scoring_mode == "lexical_dense" and best_dense >= 0.45
        )
        if not relevant:
            not_relevant_docs.append(
                {"source_id": doc["source_id"], "document_name": doc["document_name"]}
            )
            continue

        scored_cands.sort(key=lambda row: (-row[0], row[1].rec_idx, row[1].sent_idx))
        chosen = scored_cands[: max(1, sentences_per_doc)]
        indices_by_rec: dict[int, set[int]] = {}
        for _, cand in chosen:
            units = doc_record_units[(doc_idx, cand.rec_idx)]
            slot = indices_by_rec.setdefault(cand.rec_idx, set())
            for neighbor in (cand.sent_idx - 1, cand.sent_idx, cand.sent_idx + 1):
                if 0 <= neighbor < len(units):
                    slot.add(neighbor)

        doc_slices: list[dict] = []
        for rec_idx in sorted(indices_by_rec):
            rec = doc["records"][rec_idx]
            units = doc_record_units[(doc_idx, rec_idx)]
            raw_spans = [(units[i][1], units[i][2]) for i in sorted(indices_by_rec[rec_idx])]
            for w_start, w_end in _merge_windows(raw_spans):
                doc_slices.append(_safe_slice(rec, w_start, w_end, doc["document_name"]))
        if doc_slices:
            per_doc_slices.append(doc_slices)
            selected_docs.append(
                {"source_id": doc["source_id"], "document_name": doc["document_name"]}
            )
        else:
            not_relevant_docs.append(
                {"source_id": doc["source_id"], "document_name": doc["document_name"]}
            )

    selected_records: list[dict] = []
    used_chars = 0
    if per_doc_slices:
        max_rank = max(len(s) for s in per_doc_slices)
        for rank in range(max_rank):
            for doc_slices in per_doc_slices:
                if rank >= len(doc_slices):
                    continue
                rec = doc_slices[rank]
                rec_len = len(rec.get("text", ""))
                if selected_records and used_chars + rec_len > max_total_chars:
                    continue
                selected_records.append(rec)
                used_chars += rec_len

    summary_note = (
        f"Đã đối chiếu {len(considered)}/{total_docs} tài liệu liên quan nhất trong lớp."
        if truncated
        else None
    )
    coverage = {
        "total_documents": total_docs,
        "considered_documents": len(considered),
        "relevant_documents": len(selected_docs),
        "not_relevant_documents": len(not_relevant_docs),
        "truncated": truncated,
        "summary_note": summary_note,
    }
    return {
        "records": selected_records,
        "selected_docs": selected_docs,
        "not_relevant_docs": not_relevant_docs,
        "coverage": coverage,
        "scoring_mode": scoring_mode,
    }
