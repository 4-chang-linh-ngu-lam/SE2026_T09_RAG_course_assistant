"""Active reading anchor, local-window retrieval, and ambiguous reference disambiguation.

Provides two deterministic, production-grade mechanisms for grounded textbook QA:
1. **Active Reading Anchor + Dual-Lane Local Window**: anchors follow-up and
   deictic questions ("k hiểu ví dụ 1", "đoạn dưới sao lại âm") to the
   student's current reading location (explicit open PDF viewport or the most
   recently cited page/section in the conversation) and fetches local chunks in
   ``[page - 1, page + 2]`` alongside global retrieval.
2. **Ambiguous Structural Reference Clarification Gate**: when a student asks
   about a generic numbered reference ("ví dụ 1", "bài 2") with *no* active
   reading anchor and *no* topic/page qualifier, and multiple distinct pages in
   the class corpus contain that label, returns a truthful clarification prompt
   asking which chapter/lesson/page they mean instead of blindly refusing with
   ``no_evidence``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from app.integrations.document_client import ActiveGrant, GrantSnapshot

AnchorOrigin = Literal["explicit_page", "viewport", "history"]

_EXPLICIT_PAGE_RE = re.compile(
    r"(?<!\w)(?:trang|tr\.?|page|p\.?)\s*(\d{1,4})(?!\d)",
    re.IGNORECASE,
)


def extract_explicit_page(question: str) -> int | None:
    """Detect an explicit page number in the student's question (e.g. 'ví dụ 1 trang 6')."""
    if not question:
        return None
    m = _EXPLICIT_PAGE_RE.search(question)
    if not m:
        return None
    val = int(m.group(1))
    return val if 1 <= val <= 5000 else None


@dataclass(frozen=True)
class ReadingAnchor:
    document_id: UUID
    source_id: str
    page: int
    section: str | None = None
    document_name: str | None = None
    origin: AnchorOrigin = "history"


@dataclass(frozen=True)
class StructuralRef:
    kind: str
    number: str
    display: str
    pattern: re.Pattern[str]


# Structural textbook labels that commonly repeat across chapters.
_STRUCTURAL_REF_RE = re.compile(
    r"(?<!\w)("
    r"ví\s+dụ|vi\s+du|vd|"
    r"bài\s+tập|bai\s+tap|bài|bai|"
    r"câu|cau|"
    r"hình(?:\s+vẽ)?|hinh(?:\s+ve)?|"
    r"bảng|bang|"
    r"định\s+l[íý]|dinh\s+l[iy]|"
    r"hoạt\s+động|hoat\s+dong|"
    r"luyện\s+tập|luyen\s+tap|"
    r"thí\s+nghiệm|thi\s+nghiem|"
    r"mục|muc|phần|phan"
    r")\s*\.?\s*(\d+(?:\.\d+)*)\b",
    re.IGNORECASE,
)

_KIND_CANONICAL: dict[str, tuple[str, str]] = {
    "ví dụ": ("Ví dụ", r"(?:ví\s+dụ|vi\s+du|vd)"),
    "vi du": ("Ví dụ", r"(?:ví\s+dụ|vi\s+du|vd)"),
    "vd": ("Ví dụ", r"(?:ví\s+dụ|vi\s+du|vd)"),
    "bài tập": ("Bài tập", r"(?:bài\s+tập|bai\s+tap|bài|bai)"),
    "bai tap": ("Bài tập", r"(?:bài\s+tập|bai\s+tap|bài|bai)"),
    "bài": ("Bài", r"(?:bài(?:\s+tập)?|bai(?:\s+tap)?)"),
    "bai": ("Bài", r"(?:bài(?:\s+tập)?|bai(?:\s+tap)?)"),
    "câu": ("Câu", r"(?:câu|cau)"),
    "cau": ("Câu", r"(?:câu|cau)"),
    "hình": ("Hình", r"(?:hình(?:\s+vẽ)?|hinh(?:\s+ve)?)"),
    "hình vẽ": ("Hình", r"(?:hình(?:\s+vẽ)?|hinh(?:\s+ve)?)"),
    "hinh": ("Hình", r"(?:hình(?:\s+vẽ)?|hinh(?:\s+ve)?)"),
    "hinh ve": ("Hình", r"(?:hình(?:\s+vẽ)?|hinh(?:\s+ve)?)"),
    "bảng": ("Bảng", r"(?:bảng|bang)"),
    "bang": ("Bảng", r"(?:bảng|bang)"),
    "định lí": ("Định lí", r"(?:định\s+l[íý]|dinh\s+l[iy])"),
    "định lý": ("Định lí", r"(?:định\s+l[íý]|dinh\s+l[iy])"),
    "dinh li": ("Định lí", r"(?:định\s+l[íý]|dinh\s+l[iy])"),
    "dinh ly": ("Định lí", r"(?:định\s+l[íý]|dinh\s+l[iy])"),
    "hoạt động": ("Hoạt động", r"(?:hoạt\s+động|hoat\s+dong)"),
    "hoat dong": ("Hoạt động", r"(?:hoạt\s+động|hoat\s+dong)"),
    "luyện tập": ("Luyện tập", r"(?:luyện\s+tập|luyen\s+tap)"),
    "luyen tap": ("Luyện tập", r"(?:luyện\s+tập|luyen\s+tap)"),
    "thí nghiệm": ("Thí nghiệm", r"(?:thí\s+nghiệm|thi\s+nghiem)"),
    "thi nghiem": ("Thí nghiệm", r"(?:thí\s+nghiệm|thi\s+nghiem)"),
    "mục": ("Mục", r"(?:mục|muc)"),
    "muc": ("Mục", r"(?:mục|muc)"),
    "phần": ("Phần", r"(?:phần|phan)"),
    "phan": ("Phần", r"(?:phần|phan)"),
}

# Deictic cues indicating the student is referring to their current reading spot.
_LOCAL_DEICTIC_RE = re.compile(
    r"(?<!\w)(?:"
    r"ở\s+trên|ở\s+dưới|phía\s+trên|phía\s+dưới|ngay\s+trên|ngay\s+dưới|"
    r"đoạn\s+(?:này|trên|dưới|vừa\s+rồi)|"
    r"chỗ\s+(?:này|đó|trên|dưới)|"
    r"phần\s+(?:này|trên|dưới)|"
    r"trang\s+này|mục\s+này|"
    r"(?:ví\s+dụ|bài|bảng|hình|công\s+thức|định\s+l[íý]|chứng\s+minh)\s+(?:này|trên|dưới|đó|vừa\s+rồi)"
    r")(?!\w)",
    re.IGNORECASE,
)

# Qualifiers that already disambiguate a structural ref (page, chapter, math formula, etc.).
_QUALIFIER_RE = re.compile(
    r"(?:"
    r"\b(?:trang|tr\.|page|p\.|chương|chuong|chuyên\s+đề|tiết)\s*\d+"
    r"|[=<>≤≥√∫∑]|\\frac|f\s*\(|y\s*="
    r")",
    re.IGNORECASE,
)

# Generic filler words that do NOT narrow down which "Ví dụ 1" the student means.
_GENERIC_FILLER = frozenset({
    "k", "ko", "kh", "khong", "không", "chua", "chưa", "hieu", "hiểu",
    "giai", "giải", "thich", "thích", "cho", "minh", "mình", "em", "toi", "tôi",
    "ban", "bạn", "lumi", "oi", "ơi", "la", "là", "gi", "gì", "sao", "nhu", "như",
    "the", "thế", "nao", "nào", "lam", "làm", "xem", "giup", "giúp", "voi", "với",
    "ve", "về", "cua", "của", "trong", "tai", "tài", "lieu", "liệu", "sach", "sách",
    "lop", "lớp", "hoc", "học", "nay", "này", "do", "đó", "a", "ạ", "nhe", "nhé",
    "di", "đi", "duoc", "được", "dc", "đc", "ro", "rõ", "hon", "hơn", "don", "đơn",
    "gian", "giản", "ky", "kỹ", "ki", "kĩ", "chi", "tiết", "tiet", "tung", "từng",
    "buoc", "bước", "noi", "nói", "lai", "lại", "them", "thêm", "phan", "phần",
    "cach", "cách", "tai", "tại", "vi", "vì",
})


def _fold(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def extract_structural_ref(question: str) -> StructuralRef | None:
    """Detect a numbered structural reference such as 'ví dụ 1', 'bài 2', 'hình 1.2'."""
    if not question:
        return None
    m = _STRUCTURAL_REF_RE.search(question)
    if not m:
        return None
    raw_kind = re.sub(r"\s+", " ", m.group(1).strip().casefold())
    number = m.group(2).strip()
    display_kind, kind_regex = _KIND_CANONICAL.get(raw_kind, (raw_kind.title(), re.escape(raw_kind)))
    if display_kind == "Bài tập":
        # Vietnamese textbooks often format exercises as a "Bài tập" heading followed by "1.", "2.", ...
        pattern = re.compile(
            rf"(?:(?<!\w){kind_regex}\s*\.?\s*{re.escape(number)}(?!\d|\.\d)"
            rf"|(?<!\w)(?:bài\s+tập|bai\s+tap)\b[\s\S]{{0,180}}(?:^|\n)\s*\**\s*{re.escape(number)}\.(?!\d))",
            re.IGNORECASE,
        )
    else:
        pattern = re.compile(
            rf"(?<!\w){kind_regex}\s*\.?\s*{re.escape(number)}(?!\d|\.\d)",
            re.IGNORECASE,
        )
    return StructuralRef(
        kind=display_kind,
        number=number,
        display=f"{display_kind} {number}",
        pattern=pattern,
    )


def has_local_deictic_ref(question: str) -> bool:
    return bool(question and _LOCAL_DEICTIC_RE.search(question))


def is_underspecified_structural_query(question: str, ref: StructuralRef) -> bool:
    """Return True if *question* only asks about *ref* with no topic/page/formula qualifier."""
    if _QUALIFIER_RE.search(question):
        return False
    # Remove the structural ref itself and check remaining content words.
    remainder = _STRUCTURAL_REF_RE.sub(" ", question, count=1)
    tokens = [
        _fold(tok)
        for tok in re.findall(r"[^\W\d_]+|\d+", remainder, re.UNICODE)
        if tok.strip()
    ]
    meaningful = [tok for tok in tokens if tok not in _GENERIC_FILLER and len(tok) >= 2]
    # If <= 1 meaningful content word remains, the query is underspecified (e.g. "k hiểu ví dụ 1.")
    return len(meaningful) <= 1


def extract_reading_anchor(
    history: Any,
    scope: GrantSnapshot,
    *,
    question: str = "",
    viewport_document_id: UUID | None = None,
    viewport_page: int | None = None,
) -> ReadingAnchor | None:
    """Resolve the student's active reading location (fail-closed against *scope.grants*)."""
    by_doc_id: dict[UUID, ActiveGrant] = {g.document_id: g for g in scope.grants}
    by_source_id: dict[str, ActiveGrant] = {g.source_id: g for g in scope.grants}

    # Priority 0: Explicit page number in the student's own question ("ví dụ 1 trang 6").
    explicit_page = extract_explicit_page(question)
    if explicit_page is None and history:
        bare_num = re.fullmatch(r"\s*(\d{1,4})\s*[.,!?;]?\s*", question or "")
        if bare_num:
            num_val = int(bare_num.group(1))
            if 1 <= num_val <= 2000:
                for msg in reversed(history):
                    role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else None)
                    if str(role or "").upper() != "ASSISTANT":
                        continue
                    last_content = str(
                        getattr(msg, "content", None)
                        or (msg.get("content") if isinstance(msg, dict) else "")
                        or ""
                    ).casefold()
                    rendered = getattr(msg, "rendered", None)
                    if rendered is None and isinstance(msg, dict):
                        rendered = msg.get("rendered") or msg.get("rendered_payload_json")
                    if isinstance(rendered, str):
                        try:
                            rendered = json.loads(rendered)
                        except ValueError:
                            rendered = None
                    last_status = rendered.get("status") if isinstance(rendered, dict) else None
                    last_clarify = str(
                        (rendered.get("clarification_question") if isinstance(rendered, dict) else "") or ""
                    ).casefold()
                    claim_texts = " ".join(
                        str(c.get("text") or "")
                        for c in ((rendered.get("claims") if isinstance(rendered, dict) else None) or ())
                        if isinstance(c, dict)
                    ).casefold()
                    if (
                        last_status == "needs_clarification"
                        or "trang nào" in last_content
                        or "trang nào" in last_clarify
                        or "trang nào" in claim_texts
                    ):
                        explicit_page = num_val
                    break
    if explicit_page is not None and scope.grants:
        chosen: ActiveGrant | None = None
        if len(scope.grants) == 1:
            chosen = scope.grants[0]
        else:
            q_fold = _fold(question)
            for g in scope.grants:
                title = getattr(g, "document_title", None)
                if title and _fold(title) in q_fold:
                    chosen = g
                    break
            if chosen is None and viewport_document_id is not None:
                chosen = by_doc_id.get(viewport_document_id)
            if chosen is None:
                chosen = scope.grants[0]
        return ReadingAnchor(
            document_id=chosen.document_id,
            source_id=chosen.source_id,
            page=explicit_page,
            document_name=chosen.document_title,
            origin="explicit_page",
        )

    # Priority 1: Explicit open PDF reader viewport (validated against class grants).
    if viewport_document_id is not None and viewport_page is not None and viewport_page >= 1:
        grant = by_doc_id.get(viewport_document_id)
        if grant is not None:
            return ReadingAnchor(
                document_id=grant.document_id,
                source_id=grant.source_id,
                page=int(viewport_page),
                document_name=grant.document_title,
                origin="viewport",
            )

    # Priority 2: Most recent cited page from the last 2 assistant messages.
    if not history:
        return None
    assistant_checked = 0
    for msg in reversed(history):
        role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else None)
        if str(role or "").upper() != "ASSISTANT":
            continue
        assistant_checked += 1
        rendered = getattr(msg, "rendered", None)
        if rendered is None and isinstance(msg, dict):
            rendered = msg.get("rendered") or msg.get("rendered_payload_json")
        if isinstance(rendered, str):
            try:
                rendered = json.loads(rendered)
            except ValueError:
                rendered = None
        if isinstance(rendered, dict):
            claims = rendered.get("claims") or ()
            for claim in reversed(claims):
                if not isinstance(claim, dict):
                    continue
                for cit in claim.get("citations") or ():
                    if not isinstance(cit, dict):
                        continue
                    src_id = cit.get("source_id")
                    grant = by_source_id.get(str(src_id)) if src_id else None
                    if grant is None and cit.get("document_id"):
                        try:
                            grant = by_doc_id.get(UUID(str(cit["document_id"])))
                        except ValueError:
                            grant = None
                    if grant is None:
                        continue
                    loc = cit.get("location") if isinstance(cit.get("location"), dict) else {}
                    page = loc.get("page")
                    if page is None:
                        spans = cit.get("source_spans") or ()
                        if spans and isinstance(spans[0], dict):
                            page = spans[0].get("page")
                    if isinstance(page, int) and page >= 1:
                        return ReadingAnchor(
                            document_id=grant.document_id,
                            source_id=grant.source_id,
                            page=page,
                            section=loc.get("section") if isinstance(loc.get("section"), str) else None,
                            document_name=(
                                loc.get("document_name")
                                if isinstance(loc.get("document_name"), str)
                                else grant.document_title
                            ),
                            origin="history",
                        )
        if assistant_checked >= 2:
            break
    return None


def _record_page(record: dict[str, Any]) -> int | None:
    for key in ("page", "page_start", "page_number"):
        val = record.get(key)
        if isinstance(val, int) and val >= 1:
            return val
    spans = record.get("source_spans") or ()
    if spans and isinstance(spans[0], dict):
        p = spans[0].get("page")
        if isinstance(p, int) and p >= 1:
            return p
    return None


def local_anchor_records(
    records: list[dict[str, Any]],
    anchor: ReadingAnchor,
    *,
    structural_ref: StructuralRef | None = None,
    page_before: int = 1,
    page_after: int = 2,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Select chunks near *anchor.page* in *anchor.source_id*, prioritizing *structural_ref* hits."""
    if not records:
        return []
    lo = max(1, anchor.page - page_before)
    hi = anchor.page + page_after
    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    for idx, rec in enumerate(records):
        if str(rec.get("source_id") or "") != anchor.source_id:
            continue
        pg = _record_page(rec)
        if pg is None or pg < lo or pg > hi:
            continue
        text = str(rec.get("text") or "")
        if not text.strip():
            continue
        ref_hit = 1 if (structural_ref is not None and structural_ref.pattern.search(text)) else 0
        dist = abs(pg - anchor.page)
        # Prefer: structural_ref match first, then closest page (with anchor.page and +1 favored), then order
        scored.append((-ref_hit, dist, idx, rec))
    if not scored:
        return []
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    selected: list[dict[str, Any]] = []
    seen_indices: set[int] = set()
    for ref_neg, _dist, idx, rec in scored:
        if idx not in seen_indices:
            selected.append(rec)
            seen_indices.add(idx)
        # Sibling continuation expansion: if a chunk matches a structural ref (e.g.
        # "Ví dụ 1"), always pull the immediately following chunk in the same
        # document so the example's full solution is never truncated at a window boundary.
        if ref_neg < 0 and idx + 1 < len(records) and (idx + 1) not in seen_indices:
            nxt = records[idx + 1]
            if str(nxt.get("source_id") or "") == anchor.source_id and str(nxt.get("text") or "").strip():
                selected.append(nxt)
                seen_indices.add(idx + 1)
        if len(selected) >= limit:
            break
    return selected[:limit]


def collect_structural_ref_matches(
    record_sets: list[list[dict[str, Any]]],
    ref: StructuralRef,
) -> list[tuple[str, int, str]]:
    """Find distinct (document_name, page, snippet) occurrences of *ref* across class records."""
    seen: set[tuple[str, int]] = set()
    matches: list[tuple[str, int, str]] = []
    for records in record_sets:
        for rec in records:
            text = str(rec.get("text") or "")
            if not text or not ref.pattern.search(text):
                continue
            pg = _record_page(rec)
            if pg is None:
                continue
            doc_name = str(rec.get("document_name") or rec.get("title") or "Tài liệu lớp")
            key = (doc_name, pg)
            if key in seen:
                continue
            seen.add(key)
            snippet = " ".join(text.split())[:100]
            matches.append((doc_name, pg, snippet))
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches


def build_out_of_range_page_notice(
    document_name: str,
    requested_page: int,
    min_page: int | None,
    max_page: int | None,
) -> dict[str, Any]:
    """Return a truthful notice when the student explicitly requests a page outside the document."""
    if min_page is not None and max_page is not None:
        range_text = f" (tài liệu hiện có từ trang **{min_page}** đến trang **{max_page}**)"
    else:
        range_text = ""
    text = (
        f"Tài liệu **{document_name}** không có **trang {requested_page}**{range_text}. "
        f"Bạn kiểm tra lại số trang giúp Lumi nhé?"
    )
    return {
        "status": "insufficient_evidence",
        "notice": None,
        "claims": [
            {
                "text": text,
                "basis": "general",
                "citations": [],
            }
        ],
        "missing_parts": [f"Trang {requested_page} không tồn tại trong tài liệu lớp"],
        "clarification_question": f"Bạn đang muốn xem trang nào trong khoảng trang {min_page}–{max_page}?"
        if min_page is not None and max_page is not None
        else "Bạn kiểm tra lại số trang giúp Lumi nhé?",
        "flags": ["explicit_page_out_of_range"],
        "provenance": [],
    }


def build_ambiguous_ref_clarification(
    ref: StructuralRef,
    matches: list[tuple[str, int, str]],
) -> dict[str, Any]:
    """Build a friendly, truthful clarification rendered payload when *ref* is ambiguous."""
    total = len(matches)
    if total <= 4:
        locs = ", ".join(f"**{doc}** (Trang {pg})" for doc, pg, _ in matches)
        text = (
            f"Trong tài liệu lớp có **{total}** mục trùng tên **{ref.display}** "
            f"tại: {locs}. Bạn đang muốn Lumi giải thích **{ref.display}** ở trang hoặc phần nào?"
        )
    else:
        sample = ", ".join(f"**{doc}** (Trang {pg})" for doc, pg, _ in matches[:3])
        text = (
            f"Trong tài liệu lớp có rất nhiều mục **{ref.display}** "
            f"(tìm thấy **{total}** vị trí ở các bài/chương khác nhau, ví dụ {sample}…). "
            f"Bạn đang hỏi **{ref.display}** thuộc **bài/chương nào** hoặc **trang nào** "
            f"(hoặc gửi kèm một cụm từ ngắn trong đề) để Lumi tìm đúng chỗ và giải thích cho bạn nhé?"
        )
    return {
        "status": "answered",
        "notice": None,
        "claims": [
            {
                "text": text,
                "basis": "general",
                "label": "Cần làm rõ vị trí tài liệu",
                "citations": [],
            }
        ],
        "missing_parts": [],
    }
