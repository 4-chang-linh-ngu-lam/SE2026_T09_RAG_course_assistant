"""Conservative, inspectable query plans for educational text, not an LLM router."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

PLAN_VERSION = "idp-text-search-plan-3"
_COMPARE = re.compile(r"^(?:so sánh|compare)\s+(.+?)\s+(?:và|với|and|with)\s+(.+?)[?.!]*$", re.I)
_ANCHOR = re.compile(
    r"(?<!\w)(bài tập|câu hỏi|bài|câu|ví dụ|hoạt động|hình vẽ|hình|bảng|biểu đồ|sơ đồ|đồ thị|công thức|"
    r"exercise|problem|question|example|activity|section|mục|slide|trang|page|"
    r"figure|fig\.?|table|chart|diagram|graph|formula)\s+(\d+(?:\.\d+)*)(?!\w|\.\d)",
    re.I,
)
_CONTEXT_REFERENCE = re.compile(
    r"\b(?:nó|đó|đây|này|ấy|cái này|cái đó|điều này|điều đó|người này|vị này|sự kiện này|"
    r"sau đó|khi đó|ông ấy|bà ấy|anh ấy|chị ấy|cô ấy|họ|người đó|vị đó|"
    r"it|this|that|they|he|she|then|there)\b",
    re.IGNORECASE,
)
_AMBIGUOUS_QUERY = re.compile(
    r"\b(?:điều gì|những gì|lý do|các loại|loại nào|what|which|who|where|when)\b",
    re.IGNORECASE,
)
_GENERIC_REFERENCE = re.compile(
    r"\b(?:bài viết|một sản phẩm|sản phẩm|trang này|điều này|"
    r"các chế độ|các dịch vụ|cách tiếp cận|phương pháp|khu vực pháp lý)\b"
    r"|^(?:còn|thế còn|vậy còn|ngoài ra|bạn)\b"
    r"|\b(?:ai|gì|nào|người|cơ sở|loại)\s+khác\b"
    r"|\b(?:ý em là|ý tôi là|ý mình là|không phải|bước\s+\d+|mục\s+thứ|"
    r"phần\s+thứ|ví dụ trên|công thức trên|giải thích kỹ hơn|nói rõ hơn)\b",
    re.IGNORECASE,
)
_STOP = set("a an the is are of in on for to and or with what how which compare versus và với của là có các những một về ở cho nào gì hãy so sánh sự giữa".split())


def normalized(text):
    return unicodedata.normalize("NFC", text).casefold()


def terms(text):
    # Preserve accents, chemical subscripts and unit expressions such as m/s².
    return re.findall(r"[^\W_]+(?:[/·^−+\-][^\W_]+)*", normalized(text), re.UNICODE)


def topic_terms(text):
    return set(terms(text)) - _STOP


def has_anaphoric_reference(query: str) -> bool:
    """Recognize reference words without treating common adverbials as coreference."""
    if not isinstance(query, str):
        return False
    query = normalized(query).strip()
    query = re.sub(r"\b(?:gần|tại|ở)\s+đây\b|\bdo\s+đó\b", " ", query)
    return bool(_CONTEXT_REFERENCE.search(query))


def anchors(text):
    return {(normalized(m[1]), m[2]) for m in _ANCHOR.finditer(normalized(text))}


_SIMPLE_CONVERSATION = {
    "xin chào", "chào", "chào bạn", "hello", "hi", "hey",
    "cảm ơn", "cảm ơn bạn", "cảm ơn nhé", "cảm ơn rất nhiều", "cảm ơn bạn rất nhiều",
    "cảm ơn bạn rất nhiều nhé", "thanks", "thank you",
    "tạm biệt", "tạm biệt nhé", "tạm biệt bạn", "bye", "goodbye",
    "bạn khỏe không", "bạn là ai", "bạn tên gì", "bạn là gì",
    "bạn có thể giúp gì", "giúp gì được bạn", "bạn có thể làm gì",
}


def is_simple_conversation_query(query: str) -> bool:
    if not isinstance(query, str) or len(query) > 120:
        return False
    value = normalized(query).strip().strip(" .!?")
    return value in _SIMPLE_CONVERSATION


def should_use_context_hint(query: str, context_hint: str) -> bool:
    """Keep conversation context only when it can resolve the current query.

    A full previous answer can be a strong distractor for a self-contained
    question. Explicit references always opt in. Otherwise require topic
    overlap, with an ambiguity cue or a very short query allowing a single
    shared term.
    """
    if not isinstance(query, str) or not isinstance(context_hint, str):
        return False
    hint = context_hint.strip()
    if not hint:
        return False
    query = normalized(query).strip()
    if has_anaphoric_reference(query) or _GENERIC_REFERENCE.search(query):
        return True
    query_topics = topic_terms(query)
    shared = query_topics & topic_terms(hint)
    if len(query_topics) <= 2:
        return bool(shared)
    return len(shared) >= 2 or bool(shared and _AMBIGUOUS_QUERY.search(query))


@dataclass(frozen=True)
class SearchRequest:
    query: str
    facets: tuple[str, ...] = ()
    context_hint: str = ""
    scope_source_ids: frozenset[str] | None = None
    focus_source_ids: frozenset[str] = frozenset()


_VN_SHORTHAND = {
    "ct": "công thức",
    "cthh": "công thức hóa học",
    "ctct": "công thức cấu tạo",
    "pt": "phương trình",
    "pthh": "phương trình hóa học",
    "bpt": "bất phương trình",
    "hpt": "hệ phương trình",
    "ntn": "như thế nào",
    "vd": "ví dụ",
    "kn": "khái niệm",
    "dn": "định nghĩa",
    "tc": "tính chất",
    "tchh": "tính chất hóa học",
    "tcvl": "tính chất vật lí",
    "kl": "khối lượng",
    "tt": "thể tích",
    "hs": "hàm số",
    "bdt": "bất đẳng thức",
    "dt": "diện tích",
    "cv": "chu vi",
    "ko": "không",
    "dc": "được",
    "đc": "được",
}
_VN_SHORTHAND_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_VN_SHORTHAND, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def expand_vietnamese_shorthand(query: str) -> str:
    """Expand common Vietnamese student abbreviations for retrieval recall without altering the user query."""
    if not isinstance(query, str) or not query.strip():
        return query
    return _VN_SHORTHAND_RE.sub(lambda m: _VN_SHORTHAND[m.group(1).casefold()], query)


def make_plan(request, *, decompose_comparisons=True):
    if not isinstance(request, SearchRequest):
        raise ValueError("SearchRequest required")
    if not isinstance(request.query, str) or not request.query.strip() or len(request.query) > 8192:
        raise ValueError("query must contain 1..8192 characters")
    if not isinstance(request.context_hint, str) or len(request.context_hint) > 2048:
        raise ValueError("context_hint must be a string of at most 2048 characters")
    if not isinstance(request.facets, tuple) or len(request.facets) > 3 or any(
            not isinstance(x, str) or not x.strip() or len(x) > 512 for x in request.facets):
        raise ValueError("at most three nonempty explicit facets required")
    for value in (request.scope_source_ids, request.focus_source_ids):
        if value is not None and (not isinstance(value, frozenset) or any(
                not isinstance(x, str) or not x for x in value)):
            raise ValueError("source scopes must be explicit frozensets of IDs")
    if request.focus_source_ids is None:
        raise ValueError("focus_source_ids must be an explicit frozenset")
    query = unicodedata.normalize("NFC", request.query).strip()
    facets, basis = list(request.facets), "caller_facets" if request.facets else "original_query"
    match = _COMPARE.fullmatch(query) if decompose_comparisons and not facets else None
    if match and all(1 <= len(x.strip()) <= 120 for x in match.groups()):
        facets, basis = [x.strip() for x in match.groups()], "simple_explicit_comparison"
    expanded = expand_vietnamese_shorthand(query)
    base_queries = [query, expanded] if expanded != query else [query]
    queries = list(dict.fromkeys(base_queries + facets))
    use_context = should_use_context_hint(query, request.context_hint)
    if use_context:
        queries = [f"{request.context_hint.strip()}\n{x}" for x in queries]
    return {"version": PLAN_VERSION, "queries": queries, "facets": facets, "basis": basis,
        "anchors": sorted(anchors(query)), "has_context_hint": use_context,
        "claims_semantic_understanding": False}


def facet_supported(facet, records):
    """Lexical topic mention only, NOT sufficient evidence or answerability."""
    wanted = topic_terms(facet)
    return bool(wanted) and any(wanted <= set(terms(r["text"])) for r in records)
