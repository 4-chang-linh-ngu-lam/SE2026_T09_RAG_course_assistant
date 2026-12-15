"""Zero-LLM soft-landing pointer helpers when grounded synthesis refuses."""

from __future__ import annotations

import re

from rag.citations.source_quotes import SourceBoundSchemaError, non_overlapping_sentence_units
from rag.generation.contracts.citations import quote_enums, resolve
from rag.generation.contracts.errors import ContractError, norm_key
from rag.generation.policy.config import grade_band
from rag.generation.tasks.qa.step import _META_STEP_RE

_TOC_DOTS_RE = re.compile(r"(?:\.\s*){4,}|\bmục\s+lục\b", re.IGNORECASE)
_QUESTION_STOPWORDS = frozenset(
    {
        "là", "gì", "của", "và", "trong", "cho", "với", "như", "nào", "thế", "ra",
        "sao", "tại", "vì", "có", "không", "được", "các", "một", "những", "cách",
        "giải", "tìm", "tính", "làm", "giúp", "mình", "em", "bạn", "tôi", "ạ",
        "nhé", "vậy", "thì", "khi", "nếu", "về", "ở", "đây", "đó", "này", "kia",
        "theo", "trình", "bày", "nêu", "hãy", "hỏi", "biết", "hiểu", "rõ", "thêm",
    }
)
_DISTINCTIVE_TOKEN_RE = re.compile(
    r"(?:y''|y'|c_?\d+|λ|\\[a-z]+|\b\d+(?:[.,]\d+)?\b|[a-zA-Z]\^\d+)",
    re.IGNORECASE,
)
_SOFT_LANDING_TEXT = (
    "Tài liệu lớp chưa đủ căn cứ để trả lời trực tiếp; phần liên quan có thể xem ở trích dẫn dưới đây."
)
_SOFT_LANDING_TEXT_THCS = (
    "Tài liệu lớp chưa đủ căn cứ để Lumi trả lời trực tiếp câu hỏi này của em. "
    "Em xem thử các trích dẫn liên quan bên dưới nhé, hoặc hỏi cụ thể hơn một chút để Lumi tìm lại giúp em."
)
_SOFT_LANDING_TEXT_THPT = (
    "Tài liệu lớp chưa đủ căn cứ để mình trả lời trực tiếp câu hỏi này của bạn. "
    "Bạn xem thử các trích dẫn liên quan bên dưới, hoặc hỏi cụ thể hơn để mình tìm lại nhé."
)


def _content_terms(text: str) -> set[str]:
    return {
        tok
        for tok in norm_key(text).split()
        if len(tok) >= 2 and tok not in _QUESTION_STOPWORDS and not tok.isdigit()
    }


def _distinctive_tokens(text: str) -> set[str]:
    return {m.group(0).casefold() for m in _DISTINCTIVE_TOKEN_RE.finditer(text)}


def _build_soft_landing_pointer(
    question: str, evidence: list[dict], *, intent: str, grade: int | None = None
) -> dict | None:
    """Zero-LLM 5-gate (G1-G5; G4 completed in locate_citations) soft landing pointer."""
    if intent in ("OUT_OF_SCOPE", "META") or not evidence:
        return None
    q_terms = _content_terms(question)
    q_distinct = _distinctive_tokens(question)
    if len(q_terms) < 2 and not q_distinct:
        return None

    selected_cites: list[dict] = []
    used_pages: set[tuple[str | None, int | None]] = set()
    for item in evidence:
        rec = item.get("record") or {}
        arms = set(rec.get("_retrieval_arms") or ())
        # G1: strict consensus between dense and primary lexical arms (not accent_fallback alone).
        if not ({"dense", "lexical"} <= arms):
            continue
        text = item.get("text", "")
        title = item.get("title", "")
        # G3: exclude headings, TOC, or chapter overview stubs.
        if (
            len(text.strip()) < 40
            or _TOC_DOTS_RE.search(text)
            or _TOC_DOTS_RE.search(title)
            or _META_STEP_RE.search(text)
        ):
            continue
        try:
            enums = quote_enums([item])
        except (SourceBoundSchemaError, ContractError, ValueError):
            continue
        allowed = set(enums.get(item["id"], ()))
        if not allowed:
            continue
        best_quote = None
        best_score = 0
        for unit, _, _ in non_overlapping_sentence_units(text):
            if unit not in allowed:
                continue
            u_terms = _content_terms(unit)
            u_distinct = _distinctive_tokens(unit)
            term_hits = len(q_terms & u_terms)
            distinct_hits = len(q_distinct & u_distinct)
            # G2: >= 2 distinct content terms OR >= 1 distinctive math/numeric/LaTeX token.
            if term_hits >= 2 or distinct_hits >= 1:
                score = term_hits + 2 * distinct_hits
                if score > best_score:
                    best_score = score
                    best_quote = unit
        if best_quote is None:
            continue
        try:
            resolved = resolve([{"id": item["id"], "quote": best_quote}], [item], enums)
        except (SourceBoundSchemaError, ContractError, ValueError):
            continue
        if not resolved:
            continue
        cite = resolved[0]
        rec_page = rec.get("page") if type(rec.get("page")) is int else None
        if rec_page is None:
            for sp in cite.get("source_spans") or ():
                if isinstance(sp, dict) and type(sp.get("page")) is int:
                    rec_page = sp["page"]
                    break
        page_key = (cite.get("source_id"), rec_page)
        if rec_page is not None and page_key in used_pages:
            continue
        if rec_page is not None:
            used_pages.add(page_key)
        selected_cites.append(cite)
        if len(selected_cites) >= 2:
            break

    if not selected_cites:
        return None
    landing_text = (
        _SOFT_LANDING_TEXT_THCS if grade_band(grade) == "THCS" else _SOFT_LANDING_TEXT_THPT
    )
    return {
        "version": "soft-landing-1",
        "status": "insufficient_evidence",
        "claims": [{"text": landing_text, "basis": "source", "evidence": selected_cites}],
        "missing_parts": [],
        "_soft_landing": True,
    }
