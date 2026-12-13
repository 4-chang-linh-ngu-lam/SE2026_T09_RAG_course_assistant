"""Optional query planning for conversation-aware and multi-hop retrieval.

The planner decides which additional queries to run.  It never supplies
evidence and it never changes the answer contract.  Every query is executed by
the already-authorized retriever owned by ``RagPipeline``.
"""
from __future__ import annotations

import copy
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping

from ..search.retrieval_plan import should_use_context_hint


MULTIHOP_VERSION = "idp-rag-multihop-planner-20"
FOLLOW_UP_VERSION = "idp-rag-evidence-follow-up-6"
ANALYZER_FOLLOW_UP_VERSION = "idp-rag-evidence-analyzer-follow-up-3"
_FOLLOW_UP = re.compile(
    r"\b(?:nó|này|đó|đây|người này|vị này|sự kiện này|sau đó|khi đó|cái đó|"
    r"ông ấy|bà ấy|anh ấy|chị ấy|cô ấy|họ|người đó|vị đó|"
    r"it|this|that|they|he|she|then|there)\b"
    r"|\bcòn\b.{0,100}\b(?:thì sao|nữa thì sao|what about)\b",
    re.IGNORECASE,
)
_SINGLE_TARGET_QUERY = re.compile(
    r"\b(?:biệt danh|nickname)\b",
    re.IGNORECASE,
)
_WORK_REFERENCE = re.compile(r"\b(?:tác phẩm|bộ phim|phim|album|film|movie|work)\b", re.IGNORECASE)
_WORK_ORDINAL_QUERY = re.compile(
    r"\b(?:tác phẩm|bộ phim|phim|album|film|movie|work)\b.*\b(?:thứ mấy|which (?:studio )?album number|which installment|nth)\b",
    re.IGNORECASE,
)
_COUNT_REQUEST = re.compile(r"\b(?:bao nhiêu|tổng cộng|how many|total)\b", re.IGNORECASE)
_AWARD_REFERENCE = re.compile(r"\b(?:oscar|giải|award)\b", re.IGNORECASE)
_RANKING_QUERY = re.compile(
    r"\b(?:lớn thứ mấy|xếp hạng|đứng thứ|ranking|rank|ranked)\b",
    re.IGNORECASE,
)
_CHAINED_RELATION = re.compile(
    r"\b(?:chồng|vợ|cha|mẹ|con|anh|chị|em|husband|wife|father|mother|son|daughter|"
    r"con trai|con gái|người con trai|người con gái)\s+(?:của|of|là)\b",
    re.IGNORECASE,
)
_SYNTHESIS_CUE = re.compile(
    r"\b(?:so sánh|so với|compare|versus|khác nhau giữa|"
    r"difference between|older|younger|larger than|smaller than|"
    r"same (?:nationality|neighborhood|country|city|team)|both\b|common to both|"
    r"khác biệt.{0,120}\b(?:giữa|between)\b|lớn tuổi hơn|nhỏ tuổi hơn|"
    r"nhiều hơn|ít hơn|bên nào.{0,80}(?:hơn|ít)|"
    r"tổng cộng|how many awards|how many total|thứ mấy|xếp hạng|đứng thứ|ranking|rank)\b",
    re.IGNORECASE,
)
_MULTI_QUESTION_FOLLOWUP = re.compile(
    r"[?？]\s*(?=(?:nó|đó|đây|điều\s+(?:đó|này)|các|những|"
    r"điều\s+gì|cái\s+gì|ai|sao|what|who|where|when|why|how|"
    r"and\s+(?:what|who|how))\b)",
    re.IGNORECASE,
)
_MULTI_ATTRIBUTE_QUERY = re.compile(
    r"\b(?:bao nhiêu|khi nào|ở đâu|ai|cái gì|gì|nào|là gì|how many|when|where|who|what)\b"
    r".{0,140}\b(?:và|cũng|đồng thời|and|also)\b.{0,140}"
    r"\b(?:bao nhiêu|khi nào|ở đâu|ai|cái gì|gì|nào|là gì|how many|when|where|who|what)\b",
    re.IGNORECASE,
)
_COMPOUND_QUERY_JOINER = re.compile(
    r"(?:[,;]|\b(?:va|cung|dong\s+thoi|and|also)\b)", re.IGNORECASE
)
# Segment-level gating intentionally excludes bare English auxiliaries such as
# ``is/are/were``.  They occur inside a clause like ``provinces and phu were
# there`` and would incorrectly turn one requested fact into two queries.
_COMPOUND_SEGMENT_CUE = re.compile(
    r"\b(?:bao\s+nhieu|khi\s+nao|o\s+dau|ai|cai\s+gi|gi|nao|la\s+gi|"
    r"ra\s+sao|nhu\s+the\s+nao|khong|how\s+many|when|where|who|what|which|how|why)\b",
    re.IGNORECASE,
)
_COMPOUND_QUERY_QUANTIFIED_CUE = re.compile(
    r"\b(?:nhung|moi|cac|both|each|what\s+roles?|which\s+roles?)\b"
    r".{0,100}\b(?:nao|gi|la\s+gi|what|which|how)\b",
    re.IGNORECASE,
)
_STATUS_FACET = re.compile(
    r"\b(?:tinh\s+trang|dac\s+diem|tinh\s+hinh|hoan\s+canh|"
    r"nguyen\s+nhan|van\s+de)\b",
    re.IGNORECASE,
)
_SHARED_REQUIREMENT_PREDICATE = re.compile(
    r"\b(?:đặt\s+ra|đưa\s+ra|gây\s+ra|dẫn\s+đến|yêu\s+cầu|đòi\s+hỏi|"
    r"dat\s+ra|dua\s+ra|gay\s+ra|dan\s+den|yeu\s+cau|doi\s+hoi)\b",
    re.IGNORECASE,
)
_FOLLOWUP_SYNTHESIS_QUERY = re.compile(
    r"\b(?:còn|vậy|thế còn|what about)\b.{0,180}\b(?:thì sao|what about)\b",
    re.IGNORECASE,
)
_PROPOSITION_SYNTHESIS_QUERY = re.compile(
    r"\btiền đề(?: khách quan)?\b.{0,100}\b(?:nào|gì|là gì)\b",
    re.IGNORECASE,
)
_SINGLE_SOURCE_PURPOSE_QUERY = re.compile(
    r"\btiền đề(?: khách quan)?\b.{0,80}\bđể\s+(?:làm|thực hiện|áp dụng)\s+gì\b",
    re.IGNORECASE,
)
_ALIAS_SYNTHESIS_QUERY = re.compile(
    r"\b(?:tên tiếng anh|tên gọi tiếng anh|english name|known in english as|"
    r"also known as|formerly known as|other names?)\b",
    re.IGNORECASE,
)
_FORMER_NAME_QUERY = re.compile(
    # Bare ``được gọi là`` is also ordinary definitional wording ("X được
    # gọi là gì?"), so it must not route a one-hop definition through the
    # structured synthesizer.  Alias questions retain explicit temporal/name
    # markers such as ``trước đây`` or ``còn được gọi``.
    r"\b(?:trước đây|trước kia|trước đó|tên gọi|còn được gọi|"
    r"formerly called|formerly known as|previously called|other names?)\b",
    re.IGNORECASE,
)
_COMPOSITION_RELATION = re.compile(
    r"\b(?:làm|giúp|giành|thắng|vô địch|sinh(?: ra)?|chào đời|chơi|thi đấu|"
    r"khoác áo|huấn luyện|đại diện|nhận|được biết|nổi tiếng|won|played|coached|"
    r"represented|earned|married|known|born|became|directed|written|produced|starred|"
    r"portrayed|formed|founded|recorded|co-wrote|co-authored|held|based|called|"
    r"referred to|thành công nhất|most successful|gọi là)\b",
    re.IGNORECASE,
)
_BRIDGE_ATTRIBUTE = re.compile(
    r"\b(?:nổi tiếng|được biết|vai(?: diễn)?|chức vụ|biệt danh|nickname|"
    r"chào đời|sinh(?: ra)?|ở đâu|nơi nào|what role|best known|known for|"
    r"where|when|owner|position|chủ sở hữu|đặt trụ sở|vị trí)\b",
    re.IGNORECASE,
)
_TEAM_NICKNAME_QUERY = re.compile(
    r"\b(?:đội bóng|câu lạc bộ|team|club)\b.{0,180}\b(?:biệt danh|nickname|"
    r"known as|được biết đến)\b",
    re.IGNORECASE,
)
_COMPOSED_ENTITY_QUERY = re.compile(
    r"(?:\b(?:câu lạc bộ|đội bóng|team|club|thành phố|city|tác phẩm|album|university)\b"
    r".{0,220}\b(?:huấn luyện|thi đấu|chơi|đại diện|ghi|sáng lập|formed|played|"
    r"coached|represented|scored|founded|recorded)\b"
    r".{0,220}\b(?:vô địch|champion|championship|chủ sở hữu|owner|ranking|"
    r"xếp hạng|biệt danh|nickname|đứng thứ|lớn thứ mấy)\b|"
    r"\b(?:huấn luyện|thi đấu|chơi|đại diện|ghi|sáng lập|formed|played|coached|"
    r"represented|scored|founded|recorded)\b.{0,120}"
    r"\b(?:câu lạc bộ|đội bóng|team|club|thành phố|city|tác phẩm|album|university)\b"
    r".{0,160}\b(?:vô địch|champion|championship|chủ sở hữu|owner|ranking|"
    r"xếp hạng|biệt danh|nickname|đứng thứ|lớn thứ mấy)\b)",
    re.IGNORECASE,
)
_INDIRECT_REFERENCE_QUERY = re.compile(
    r"\b(?:who|what|which|người nào|ai|cái gì)\b.{0,220}"
    r"\b(?:who|that|which|người đã|người mà|được)\s+"
    r"(?:portrayed|played|formed|founded|co-wrote|co-authored|wrote|recorded|"
    r"held|directed|starred|sáng lập|thành lập|thể hiện|đóng vai|được thành lập)\b",
    re.IGNORECASE,
)
_NESTED_RELATIVE_ENTITY_QUERY = re.compile(
    r"\b(?:whose|where|which|that)\b.{1,240}"
    r"\b(?:is|are|was|were|has|have|based|located|formed|founded|held|played)\b",
    re.IGNORECASE,
)
_LEADING_WH_QUESTION = re.compile(
    r"^\s*(?:where|which|what|who)\s+(?:is|are|was|were|does|do|did)\b",
    re.IGNORECASE,
)
_NOUN_OF_CHAIN_QUERY = re.compile(
    r"\b(?:director|producer|writer|screenwriter|author|owner|manager|leader|"
    r"president|song|title|name|position)\s+of\b.{0,220}"
    r"\b(?:based|what city|which city|where|what|who)\b",
    re.IGNORECASE,
)
_INDEPENDENT_COMPARISON = re.compile(
    r"\b(?:so sánh|so với|compare|versus|same (?:nationality|neighborhood|country|city|team)|"
    r"same nationality|both (?:from|located|based)|are .{1,100}\b(?:both|same)\b|"
    r"who is (?:older|younger)|older than|younger than|larger than|smaller than|"
    r"lớn tuổi hơn|nhỏ tuổi hơn|nhiều hơn|ít hơn)\b",
    re.IGNORECASE,
)
_BOOLEAN_ASSERTION = re.compile(
    r"(?:\b(?:phải không|đúng không|hay không|is it true)\b|"
    r"^\s*(?:is|are|was|were)\s+.{1,160})[?.!]*\s*$",
    re.IGNORECASE,
)
_QUERY_ANCHOR_STOPWORDS = {
    "the", "and", "for", "from", "with", "that", "this", "what", "who", "where",
    "when", "which", "why", "how", "many", "much", "does", "did", "was", "were",
    "are", "is", "has", "have", "had", "not", "same", "both", "whose", "their",
    "cua", "la", "nhung", "cac", "mot", "nhieu", "nao", "gi", "ai", "dau", "khi",
    "sao", "sau", "truoc", "trong", "ngoai", "voi", "tu", "den", "duoc", "co", "thi",
    "va", "hay", "hoac", "theo", "ve", "cho", "boi", "tai", "giua", "lao", "nguoi",
    "doi", "bong", "cau", "lac", "team", "teams", "club", "clubs", "role", "known",
    "famous", "best", "name", "number", "city", "university", "what", "which",
    "there", "here",
}


def _query_anchor_terms(text: str) -> set[str]:
    folded = "".join(
        char for char in unicodedata.normalize("NFD", text.casefold())
        if unicodedata.category(char) != "Mn"
    )
    terms = {
        token for token in re.findall(r"\w+", folded, flags=re.UNICODE)
        if len(token) >= 3 and token not in _QUERY_ANCHOR_STOPWORDS
    }
    terms.update(token.casefold() for token in re.findall(r"\b[A-Z]\b", text))
    return terms


def _query_is_anchored(query: str, anchors) -> bool:
    query_terms = _query_anchor_terms(query)
    return bool(query_terms and any(
        query_terms & _query_anchor_terms(anchor)
        for anchor in anchors if isinstance(anchor, str) and anchor.strip()
    ))


def _clean_planner_query(query: str) -> str:
    """Normalize harmless planner surface noise without rewriting content."""
    if not isinstance(query, str):
        return ""
    value = query.strip().lstrip("•-* \t").lstrip(".:; \t").strip()
    # Hosted planners occasionally repeat a token at a generation boundary
    # (``Trạng trạng``). Collapse only adjacent identical surface tokens; no
    # accent restoration, translation, or entity rewriting is attempted.
    value = re.sub(r"\b([^\W_]+)(?:\s+\1\b)+", r"\1", value,
                   flags=re.IGNORECASE | re.UNICODE)
    return value.strip()


def _planner_query_is_usable(query: str, anchors) -> bool:
    """Reject anchored noun fragments that cannot stand alone as searches."""
    if not query or not _query_is_anchored(query, anchors):
        return False
    terms = _query_anchor_terms(query)
    if len(terms) >= 2:
        return True
    # Very short test/entity lookups can still be valid when they contain an
    # explicit interrogative cue.  Bare one-token fragments such as ``phu
    # were there`` do not pass this branch.
    return bool(_COMPOUND_SEGMENT_CUE.search(_fold_query_text(query))
                or "?" in query or "？" in query)


def _has_nested_relative_entity(query: str) -> bool:
    """Avoid treating a leading direct WH lookup as a relative-clause chain."""
    remainder = _LEADING_WH_QUESTION.sub("", query, count=1)
    return bool(_NESTED_RELATIVE_ENTITY_QUERY.search(remainder))


def _fold_query_text(text: str) -> str:
    """Fold accents for inexpensive, language-tolerant query gates."""
    folded = "".join(
        char for char in unicodedata.normalize("NFD", text.casefold())
        if unicodedata.category(char) != "Mn"
    )
    return folded.replace("đ", "d")


_COMPOSED_ENTITY_QUERY_FOLDED = re.compile(
    _fold_query_text(_COMPOSED_ENTITY_QUERY.pattern), re.IGNORECASE,
)
_COMPOSITION_RELATION_FOLDED = re.compile(
    _fold_query_text(_COMPOSITION_RELATION.pattern), re.IGNORECASE,
)
_BOOLEAN_ASSERTION_FOLDED = re.compile(
    _fold_query_text(_BOOLEAN_ASSERTION.pattern), re.IGNORECASE,
)


def _is_boolean_assertion(query: str) -> bool:
    return bool(
        _BOOLEAN_ASSERTION.search(query)
        or _BOOLEAN_ASSERTION_FOLDED.search(_fold_query_text(query))
    )


def _composition_relations(query: str) -> list:
    matches = _COMPOSITION_RELATION.findall(query)
    return matches or _COMPOSITION_RELATION_FOLDED.findall(_fold_query_text(query))


def _is_composed_entity_query(query: str) -> bool:
    return bool(
        _COMPOSED_ENTITY_QUERY.search(query)
        or _COMPOSED_ENTITY_QUERY_FOLDED.search(_fold_query_text(query))
    )


def _has_compound_fact_clauses(query: str) -> bool:
    """Detect a bounded multi-fact question before paying for an LLM plan.

    This gate is deliberately narrower than a generic conjunction detector. A
    single question can contain ``and/và`` while still asking for one fact (for
    example, a comparison or a list). We require a clause separator plus two
    independent interrogative cues, or a quantified multi-item phrase such as
    ``những ... nào`` / ``mỗi ...``. Accent folding keeps the gate stable for
    the benchmark's accentless and mixed-text variants.
    """
    if not isinstance(query, str) or not query.strip():
        return False
    folded = _fold_query_text(query)
    if not _COMPOUND_QUERY_JOINER.search(folded):
        return False
    clauses = re.split(r"\s*[,;]\s*|\s+\b(?:va|cung|dong\s+thoi|and|also)\b\s*", folded)
    cue_count = sum(
        bool(_COMPOUND_SEGMENT_CUE.search(clause)
             or re.match(r"^\s*(?:whether|does|do|did|is|are|was|were)\b", clause))
        for clause in clauses
    )
    if cue_count >= 2:
        return True
    # A lone comma often introduces a temporal/explanatory preface rather
    # than a second fact (e.g. ``Sau khi ... , ... gì?``). Only conjunctions
    # can activate the quantified ``những ... nào`` form with one cue.
    conjunction = re.search(r"\b(?:va|cung|dong\s+thoi|and|also)\b", folded)
    return bool(conjunction and cue_count and _COMPOUND_QUERY_QUANTIFIED_CUE.search(folded))


def _compound_query_segments(query: str) -> tuple[str, ...]:
    """Return high-confidence standalone clauses for a three-fact question.

    This is a local safety net for a planner response that says ``direct`` on
    an accentless multi-clause prompt. It only activates when comma/semicolon
    or conjunction splitting produces at least three clauses that each retain
    an interrogative cue; ordinary explanatory questions therefore stay on the
    fast path.
    """
    folded = _fold_query_text(query)
    parts = re.split(r"\s*[,;]\s*|\s+\b(?:va|cung|dong\s+thoi|and|also)\b\s*", folded)
    original_parts = re.split(
        r"\s*[,;]\s*|\s+\b(?:và|cũng|đồng thời|va|and|also)\b\s*",
        query,
        flags=re.IGNORECASE,
    )
    segments = []
    for folded_part, original_part in zip(parts, original_parts):
        if _COMPOUND_SEGMENT_CUE.search(folded_part) and original_part.strip():
            segment = original_part.strip().strip("?？!。;,")
            segment = re.sub(
                r"^(?:và|cũng|đồng thời|va|and|also)\s+",
                "",
                segment,
                flags=re.IGNORECASE,
            ).strip()
            if segment and segment not in segments:
                segments.append(segment)
    return tuple(segments) if len(segments) >= 3 else ()


def _deterministic_compound_queries(query: str) -> tuple[str, ...]:
    """Build clauses locally only for a high-confidence three-fact query."""
    return _compound_query_segments(query)


def _status_facet_probe(query: str) -> str | None:
    """Build one bounded probe for a shared-predicate status question.

    Vietnamese questions sometimes put two evidence facets in one noun phrase,
    e.g. ``tình trạng phân quyền và ruộng đất đầu triều Nguyễn đặt ra ...``.
    A generator planner may preserve only the second facet.  In this narrow
    structure, retain the first status facet, the temporal/entity tail from
    the second facet, and ask for its direct description.  The probe is a
    retrieval hint only; it never supplies an answer or bypasses validation.
    """
    if not isinstance(query, str) or not query.strip():
        return None
    folded = _fold_query_text(query)
    if not (_STATUS_FACET.search(folded)
            and _COMPOUND_QUERY_QUANTIFIED_CUE.search(folded)):
        return None
    conjunction = re.search(r"\b(?:và|va|and)\b", query, re.IGNORECASE)
    if conjunction is None:
        return None
    left = query[:conjunction.start()].strip(" \t,;:-")
    # The status noun is a weak lexical anchor; the domain facet itself is
    # more discriminative for dense/lexical retrieval (``phân quyền`` beats
    # ``tình trạng phân quyền``). Keep the original wording in the user
    # question and remove only this prefix from the auxiliary probe.
    left = re.sub(
        r"^(?:tình\s+trạng|tinh\s+trang|đặc\s+điểm|dac\s+diem|"
        r"tình\s+hình|tinh\s+hinh|hoàn\s+cảnh|hoan\s+canh|"
        r"nguyên\s+nhân|nguyen\s+nhan|vấn\s+đề|van\s+de)\s+",
        "", left, flags=re.IGNORECASE,
    ).strip()
    right = query[conjunction.end():]
    predicate = _SHARED_REQUIREMENT_PREDICATE.search(_fold_query_text(right))
    if not left or predicate is None:
        return None
    # Accent folding preserves character offsets for Vietnamese text in this
    # gate, but use the original right-hand side for the emitted query.
    marker = _SHARED_REQUIREMENT_PREDICATE.search(right)
    if marker is None:
        return None
    tail = right[:marker.start()].strip(" \t,;:-")
    words = re.findall(r"[^\W_]+(?:[-'][^\W_]+)*", tail, flags=re.UNICODE)
    if len(words) < 2:
        return None
    # The first one or two words usually name the second facet; the final
    # temporal/entity tail disambiguates the document without copying that
    # facet into the probe.  Keep at most three words for a bounded query.
    context_tail = " ".join(words[-3:])
    cue = "nhu the nao" if folded == query.casefold() else "như thế nào"
    probe = f"{left} {context_tail} {cue}".strip()
    if len(probe) > 512 or probe.casefold() == query.strip().casefold():
        return None
    return probe

MULTIHOP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["normalized_query", "queries", "continue_planning"],
    "properties": {
        "normalized_query": {"type": "string", "maxLength": 512},
        "queries": {
            "type": "array", "maxItems": 3,
            "items": {"type": "string", "minLength": 1, "maxLength": 512},
        },
        "continue_planning": {"type": "boolean"},
    },
}

ANALYZER_FOLLOW_UP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["resolutions", "queries", "query_uses", "continue_planning"],
    "properties": {
        "resolutions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["query", "answer", "evidence_id"],
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 512},
                    "answer": {"type": "string", "minLength": 1, "maxLength": 160},
                    "evidence_id": {"type": "string", "minLength": 1, "maxLength": 512},
                },
            },
        },
        "queries": {
            "type": "array", "maxItems": 3,
            "items": {"type": "string", "minLength": 1, "maxLength": 512},
        },
        "query_uses": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "array", "maxItems": 3,
                "items": {"type": "integer", "minimum": 0, "maximum": 2},
            },
        },
        "continue_planning": {"type": "boolean"},
    },
}

ANALYZER_FOLLOW_UP_SYSTEM = """You are checking an evidence plan for a document-grounded RAG system.
Do not answer the user's question. Decide which requested fact is still missing.
A plan is complete only when the evidence explicitly states the final requested
relation or value for the correct entity. Identifying an intermediate entity is
not enough when its requested property is absent. Related facts about another
entity do not complete the plan.

Return resolutions for intermediate answers used from the evidence. Each
resolution must contain the information need answered by the evidence, a short
answer copied from that evidence, and the evidence item's ID. The answer must
be one contiguous verbatim substring in the evidence's original language. Do
not translate, paraphrase, add explanations, or use ellipses. If a final
requested fact is missing, return one short standalone query to find it. When
the query depends on a resolution, use the resolved entity rather than the
unresolved original subject. Use no outside knowledge and invent no facts.
Return no query and continue_planning=false only when the evidence explicitly
supports every requested part. Set continue_planning=true only when the next
query retrieves another intermediate entity rather than the final fact.

Return exactly this JSON shape:
{"resolutions":[{"query":"information need","answer":"exact evidence answer","evidence_id":"evidence ID"}],"queries":["next standalone query"],"query_uses":[[0]],"continue_planning":false}
Each query_uses entry contains the zero-based resolution indices used by the
query at the same position. Use an empty entry for an independent query. Use an
empty resolutions list when no intermediate answer is needed, and empty queries
and query_uses lists when the evidence is sufficient."""

MULTIHOP_SYSTEM = """You are a query planner for a Vietnamese document-grounded RAG system.
Use the current question and conversation context to identify missing facts
that need separate retrieval. Return exactly {"queries": [], "continue_planning": false}
when the current question can be answered after its original retrieval. For
independent missing facts, return up to three short standalone queries that can
run in parallel and set continue_planning=false. For a dependency chain, return
only the earliest query whose entity is already known, then set
continue_planning=true so later queries can use newly retrieved evidence.
Example: for “What role is Carole Lombard's husband best known for?”, first
query “Who was Carole Lombard's husband?” and continue_planning=true. Do not
query for a role using Carole Lombard as the subject. The pipeline always
retrieves the original question, so do not repeat it. Preserve names,
negation, numbers, dates and units exactly. The same rule applies when the
question asks for a property of an entity that must first be discovered. For
example, for “What rank in the US is the city where The Chicks were founded?”,
first query “Where were The Chicks founded?” and set continue_planning=true.
After evidence identifies Dallas, the next query should ask for Dallas's US
population rank. Do not issue a second query that still says only “the city
where The Chicks were founded”. For "normalized_query": if the current question
contains misspellings, Vietnamese abbreviations/teen-code (e.g. j, ntn, ko, dc,
ct, pt, mt, sp, hs, qdinh), or missing/partial Vietnamese diacritics, write the
full cleaned standard-spelling Vietnamese question in "normalized_query" (fixing
ONLY spelling, diacritics, and abbreviations without changing meaning or inventing
facts) and leave "queries": [] unless multi-hop decomposition is genuinely needed;
if the question is already clean standard spelling, return "normalized_query": "".
Never answer the question and never invent facts. An empty context means the
current question is standalone."""

FOLLOW_UP_SYSTEM = """You are the second-stage query planner for a Vietnamese
document-grounded RAG system. The first retrieval pass has returned the
evidence below. Inspect it for entities that answer an intermediate relation
in the question. If the final requested fact is still missing, return one
short standalone query using the exact entity name from the evidence. For
example, if the question asks for the best-known role of Carole Lombard's
husband and evidence says her husband was Clark Gable, return
{"queries":["What role is Clark Gable best known for?"],"continue_planning":false}.
Set continue_planning=true only when this query
will reveal an intermediate entity that must become the subject of another
retrieval query. A final answer may itself be a person, role, film, team or
company; retrieving that requested entity is the end of the chain. In the
Clark Gable example, the role is the final answer, so continue_planning=false.
Set it false when the query retrieves the final requested fact. Return no query and continue_planning=false
when the evidence already supports every requested part. Never answer the
question, invent facts, or repeat a query already executed. If the evidence
identifies an intermediate entity but does not state the requested property,
use that entity as the next query's subject. For example, if the question asks
the rank of the city where The Chicks were founded and evidence says Dallas,
ask “What is Dallas's population rank in the United States?” If evidence
already gives that rank, return no query. Preserve names, negation, numbers,
dates and units exactly."""


@dataclass(frozen=True)
class MultiHopDecision:
    """Validated planner output consumed by the pipeline."""

    mode: str = "direct"
    queries: tuple[str, ...] = ()
    requires_synthesis: bool = False
    continue_planning: bool = False

    def __post_init__(self):
        if self.mode not in {"direct", "rewrite", "decompose"}:
            raise ValueError("invalid multi-hop mode")
        if not isinstance(self.queries, tuple) or len(self.queries) > 3:
            raise ValueError("multi-hop planner supports at most three queries")
        if any(not isinstance(q, str) or not q.strip() or len(q) > 512 for q in self.queries):
            raise ValueError("multi-hop queries must be nonempty strings of at most 512 characters")
        if self.mode == "direct" and self.queries:
            raise ValueError("direct multi-hop decision cannot contain queries")
        if self.mode == "rewrite" and len(self.queries) != 1:
            raise ValueError("rewrite multi-hop decision requires one query")
        if self.mode == "decompose" and not self.queries:
            raise ValueError("decompose multi-hop decision requires queries")
        if type(self.requires_synthesis) is not bool:
            raise ValueError("requires_synthesis must be a bool")
        if type(self.continue_planning) is not bool:
            raise ValueError("continue_planning must be a bool")

    @property
    def is_additional(self):
        return bool(self.queries)


def _normalize(value: Mapping) -> MultiHopDecision:
    if not isinstance(value, Mapping) or set(value) != {"mode", "rewrite", "subqueries"}:
        raise ValueError("invalid multi-hop planner response")
    mode = value["mode"]
    rewrite = value["rewrite"]
    subqueries = value["subqueries"]
    if not isinstance(mode, str) or not isinstance(subqueries, list):
        raise ValueError("invalid multi-hop planner fields")
    if rewrite is not None and (not isinstance(rewrite, str) or not rewrite.strip()):
        raise ValueError("invalid multi-hop rewrite")
    clean = []
    for query in subqueries:
        if not isinstance(query, str) or not query.strip() or query.strip() in clean:
            continue
        clean.append(query.strip())
    if mode == "direct":
        return MultiHopDecision()
    if mode == "rewrite":
        if rewrite is None:
            raise ValueError("rewrite mode requires a rewrite")
        return MultiHopDecision(mode="rewrite", queries=(rewrite.strip(),))
    if mode == "decompose":
        return MultiHopDecision(mode="decompose", queries=tuple(clean[:3]))
    raise ValueError("invalid multi-hop mode")


def _generated_queries(value, *, max_queries, prior_queries=()):
    allowed_keys = {"queries", "continue_planning", "normalized_query"}
    if (not isinstance(value, Mapping)
            or not {"queries", "continue_planning"} <= set(value)
            or not set(value) <= allowed_keys
            or type(value["continue_planning"]) is not bool):
        raise ValueError("invalid multi-hop planner response")
    queries = value["queries"]
    if not isinstance(queries, list) or len(queries) > 3:
        raise ValueError("invalid multi-hop query list")
    prior = {query.strip() for query in prior_queries
             if isinstance(query, str) and query.strip()}
    result = []
    for query in queries:
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise ValueError("invalid multi-hop query")
        query = query.strip().lstrip("•-* \t").lstrip(".:; \t").strip()
        if query not in prior and query not in result:
            result.append(query)
    if len(result) > max_queries:
        raise ValueError("multi-hop planner exceeded query budget")
    return tuple(result), value["continue_planning"]


def _analyzer_resolutions(value, evidence):
    if (not isinstance(value, Mapping)
            or set(value) != {"resolutions", "queries", "query_uses", "continue_planning"}):
        raise ValueError("invalid evidence analyzer response")
    resolutions, queries, query_uses = value["resolutions"], value["queries"], value["query_uses"]
    if not isinstance(resolutions, list) or len(resolutions) > 3:
        raise ValueError("invalid evidence analyzer resolutions")
    if (not isinstance(queries, list) or not isinstance(query_uses, list)
            or len(queries) != len(query_uses)):
        raise ValueError("evidence analyzer query_uses must align with queries")
    records = {item["id"]: item["text"] for item in evidence}
    for resolution in resolutions:
        if (not isinstance(resolution, Mapping)
                or set(resolution) != {"query", "answer", "evidence_id"}):
            raise ValueError("invalid evidence analyzer resolution")
        query, answer, evidence_id = (resolution.get("query"), resolution.get("answer"),
                                      resolution.get("evidence_id"))
        if (not isinstance(query, str) or not query.strip() or len(query) > 512
                or not isinstance(answer, str) or not answer.strip() or len(answer) > 160
                or not isinstance(evidence_id, str) or evidence_id not in records):
            raise ValueError("evidence analyzer resolution does not match its inputs")
        normalized_answer = " ".join(answer.casefold().split())
        normalized_evidence = " ".join(records[evidence_id].casefold().split())
        if normalized_answer not in normalized_evidence:
            raise ValueError("evidence analyzer answer is not present in the cited evidence")
    for uses in query_uses:
        if (not isinstance(uses, list) or len(uses) > 3 or len(set(uses)) != len(uses)
                or any(type(index) is not int or not 0 <= index < len(resolutions) for index in uses)):
            raise ValueError("evidence analyzer query uses an invalid resolution index")


def should_plan(query: str, context_hint: str = "", *, allow_follow_up: bool = True) -> bool:
    """Gate query planning to references, relation chains and compound queries.

    A question may need synthesis without needing extra retrieval. Planning
    every synthesis cue (for example, a count or nickname question) adds a
    model round and can create irrelevant searches, so those tasks are left to
    the answer stage unless there is an explicit retrieval dependency.
    """
    # Temporal phrases meaning "formerly" in a document are not references to
    # an earlier conversation turn.
    follow_up_query = re.sub(r"\btrước (?:đây|đó|kia)\b", "", query, flags=re.IGNORECASE)
    if allow_follow_up and _FOLLOW_UP.search(follow_up_query):
        return True
    if _WORK_ORDINAL_QUERY.search(query):
        return False
    if _SINGLE_TARGET_QUERY.search(query):
        return False
    if _INDEPENDENT_COMPARISON.search(query):
        return False
    if _has_compound_fact_clauses(query):
        return True
    if (_is_composed_entity_query(query) or _INDIRECT_REFERENCE_QUERY.search(query)
            or _has_nested_relative_entity(query)
            or _NOUN_OF_CHAIN_QUERY.search(query)):
        return True
    chained_relation = _CHAINED_RELATION.search(query)
    if chained_relation and _BRIDGE_ATTRIBUTE.search(query, chained_relation.end()):
        return True
    # Counts over multiple works are usually a synthesis task; retrieval of
    # the named works can start directly from the original query.
    if (_WORK_REFERENCE.search(query) and _COUNT_REQUEST.search(query)
            and _AWARD_REFERENCE.search(query)):
        return False
    if len(_composition_relations(query)) >= 2:
        return True
    # Generic conjunctions and relation words are not enough to justify an
    # LLM planning round. If no dependency is explicit, keep the original
    # query and let the normal retriever collect evidence for synthesis.
    return bool(_RANKING_QUERY.search(query) and _is_composed_entity_query(query))


def has_explicit_composition_target(query: str) -> bool:
    """Identify direct-retrieval queries whose answer still needs composition."""
    if not isinstance(query, str):
        return False
    return bool(
        _WORK_ORDINAL_QUERY.search(query)
        or _TEAM_NICKNAME_QUERY.search(query)
        or (_COUNT_REQUEST.search(query) and _AWARD_REFERENCE.search(query))
    )


def should_synthesize(query: str) -> bool:
    """Return whether answering requires composition rather than one evidence span.

    Explanatory wording alone (why, impact, purpose, or role) does not establish
    that multiple facts must be combined. Those common one-hop questions stay
    with the extractive reader; explicit comparisons, rankings, aggregations,
    and relation chains still use structured synthesis.
    """
    if not isinstance(query, str):
        return False
    # Multiple explicit interrogative clauses require a composed answer even
    # when each clause is individually a one-hop lookup.  Requiring a follow-up
    # clause marker avoids treating question marks inside titles (e.g. "What Is
    # Life?") as a second user question.
    if (query.count("?") + query.count("？") >= 2
            and _MULTI_QUESTION_FOLLOWUP.search(query)):
        return True
    if _MULTI_ATTRIBUTE_QUERY.search(query):
        return True
    if _FOLLOWUP_SYNTHESIS_QUERY.search(query):
        return True
    if _PROPOSITION_SYNTHESIS_QUERY.search(query):
        # A direct purpose question normally has one answer-bearing source
        # sentence; keep it extractive so Vi-MRC can return that span.  The
        # elliptical proposition follow-up remains compositional.
        if _SINGLE_SOURCE_PURPOSE_QUERY.search(query):
            return False
        return True
    if (_SYNTHESIS_CUE.search(query) or _WORK_ORDINAL_QUERY.search(query)
            or _ALIAS_SYNTHESIS_QUERY.search(query)
            or _FORMER_NAME_QUERY.search(query)
            or _TEAM_NICKNAME_QUERY.search(query)
            or _is_composed_entity_query(query)
            or _has_nested_relative_entity(query)
            or _NOUN_OF_CHAIN_QUERY.search(query)):
        # A purpose question about an already named proposition is still a
        # one-source extraction task.  Routing it through the synthesis
        # contract can yield an empty fact list even when the exact sentence
        # is present in evidence.  Keep the elliptical follow-up form
        # (``Đây là tiền đề khách quan nào?``) on the synthesis route.
        if _SINGLE_SOURCE_PURPOSE_QUERY.search(query):
            return False
        return True
    if (_is_boolean_assertion(query)
            and len(_composition_relations(query)) >= 2):
        return True
    chained_relation = _CHAINED_RELATION.search(query)
    if chained_relation and _BRIDGE_ATTRIBUTE.search(query, chained_relation.end()):
        return True
    # Award totals are commonly distributed across multiple work records;
    # ordinary count lookups remain direct-reader tasks.
    relations = _composition_relations(query)
    return bool(_COUNT_REQUEST.search(query) and _AWARD_REFERENCE.search(query)
                and relations)


class CallableMultiHopPlanner:
    """Adapter for an application-owned planner or a deterministic test fixture."""

    def __init__(self, planner, *, follow_up=None, identity=None):
        if not callable(planner):
            raise ValueError("multi-hop planner must be callable")
        if follow_up is not None and not callable(follow_up):
            raise ValueError("multi-hop follow-up planner must be callable")
        self._planner = planner
        self._follow_up = follow_up
        self.identity = copy.deepcopy(identity or {"adapter": "callable-multihop-planner-1"})
        if not isinstance(self.identity, dict):
            raise ValueError("multi-hop planner identity must be a dictionary")

    def plan(self, request):
        value = self._planner(request)
        return value if isinstance(value, MultiHopDecision) else _normalize(value)

    def plan_follow_up(self, request, evidence, *, prior_queries=()):
        if self._follow_up is None:
            return MultiHopDecision()
        value = self._follow_up(request, evidence, tuple(prior_queries))
        return value if isinstance(value, MultiHopDecision) else _normalize(value)


class GeneratorMultiHopPlanner:
    """Use the injected generator for bounded query planning.

    The same generator may still be used for final answer generation. Planning
    is gated by ``should_plan`` unless ``always_plan`` is explicitly enabled;
    output is validated before retrieval. A three-query ceiling covers
    independent multi-fact prompts without
    turning ordinary direct questions into an unbounded search fan-out.
    """

    def __init__(self, generator, *, max_queries=3, max_follow_up_queries=1, always_plan=False):
        if not callable(getattr(generator, "generate", None)):
            raise ValueError("multi-hop generator must expose generate")
        if type(max_queries) is not int or not 1 <= max_queries <= 3:
            raise ValueError("max_queries must be an integer in 1..3")
        if type(max_follow_up_queries) is not int or not 0 <= max_follow_up_queries <= 1:
            raise ValueError("max_follow_up_queries must be an integer in 0..1")
        if type(always_plan) is not bool:
            raise ValueError("always_plan must be bool")
        self.generator, self.max_queries = generator, max_queries
        self.max_follow_up_queries = max_follow_up_queries
        self.always_plan = always_plan
        self.identity = {"version": MULTIHOP_VERSION, "adapter": "generator-multihop-planner-1",
                         "follow_up_version": FOLLOW_UP_VERSION,
                         "max_queries": max_queries,
                         "max_follow_up_queries": max_follow_up_queries,
                         "generator": copy.deepcopy(generator.identity)}
        if always_plan:
            self.identity["always_plan"] = True
            self.identity["analyzer_follow_up_version"] = ANALYZER_FOLLOW_UP_VERSION

    def plan(self, request):
        context_hint = request.context_hint if should_use_context_hint(
            request.query, request.context_hint
        ) else ""
        if not self.always_plan and not should_plan(request.query, context_hint):
            return MultiHopDecision()
        deterministic_queries = _deterministic_compound_queries(request.query)
        if deterministic_queries:
            anchors = (request.query, context_hint)
            queries = tuple(query for query in deterministic_queries
                            if _query_is_anchored(query, anchors))
            if len(queries) >= 2:
                return MultiHopDecision(
                    mode="decompose", queries=queries[:self.max_queries],
                    requires_synthesis=True,
                )
        payload = json.dumps({"question": request.query, "context_hint": context_hint},
                             ensure_ascii=False)
        raw = self.generator.generate([
            {"role": "system", "content": MULTIHOP_SYSTEM},
            {"role": "user", "content": payload},
        ], MULTIHOP_SCHEMA)
        if not isinstance(raw, Mapping) or raw.get("finish_reason") not in {"stop", "length"}:
            raise ValueError("multi-hop planner generation incomplete")
        try:
            value = json.loads(raw.get("text", ""))
        except (TypeError, ValueError):
            raise ValueError("multi-hop planner returned invalid JSON") from None
        queries, continue_planning = _generated_queries(value, max_queries=self.max_queries)
        raw_norm = value.get("normalized_query", "")
        normalized_query = (
            _clean_planner_query(raw_norm)
            if isinstance(raw_norm, str) and raw_norm.strip() and len(raw_norm.strip()) <= 512
            else ""
        )
        if normalized_query.casefold() == request.query.strip().casefold():
            normalized_query = ""
        anchors = (request.query, context_hint)
        queries = tuple(
            cleaned for query in queries
            if (cleaned := _clean_planner_query(query))
            and _planner_query_is_usable(cleaned, anchors)
        )
        compound_segments = _compound_query_segments(request.query)
        # Three model-generated searches are useful only when the input has
        # three independently interrogative clauses. Otherwise keep the
        # historical two-query budget so a verbose planner cannot overflow the
        # synthesis context for a two-fact question.
        if not compound_segments and len(queries) > 2:
            queries = queries[:2]
        # A model may conservatively return ``direct`` for an accentless
        # three-clause question. Add only locally verifiable clauses in that
        # narrow case; the normal two-hop planner path remains model-driven.
        if _has_compound_fact_clauses(request.query):
            for segment in compound_segments:
                if len(queries) >= self.max_queries:
                    break
                if (segment not in queries
                        and _planner_query_is_usable(segment, anchors)):
                    queries += (segment,)
            facet_probe = _status_facet_probe(request.query)
            if (facet_probe and len(queries) < self.max_queries
                    and facet_probe not in queries
                    and _planner_query_is_usable(facet_probe, anchors)):
                queries += (facet_probe,)
        if not queries and normalized_query:
            # Keep original query alongside normalized_query (mode="decompose",
            # requires_synthesis=False unless query itself needs synthesis) so
            # wrong LLM diacritic guesses never discard original folded-BM25 recall
            # and never hijack single-hop edu_tutor into reasoned_synthesis.
            return MultiHopDecision(
                mode="decompose",
                queries=(normalized_query,),
                requires_synthesis=should_synthesize(normalized_query),
                continue_planning=False,
            )
        return MultiHopDecision(
            mode="decompose" if queries else "direct",
            queries=queries,
            requires_synthesis=bool(queries) or should_synthesize(request.query),
            continue_planning=continue_planning and bool(queries),
        )

    def plan_follow_up(self, request, evidence, *, prior_queries=()):
        """Plan one bounded query from the first retrieval result.

        This method is deliberately separate from :meth:`plan`. With the
        default gate, direct queries never pay for it; ``always_plan`` permits
        an evidence check after any initial plan. The pipeline invokes it only
        after obtaining authorized evidence. The follow-up planner may identify an
        entity in the first passage and ask for the relation in the question.
        """
        if self.max_follow_up_queries == 0:
            return MultiHopDecision()
        context_hint = request.context_hint if should_use_context_hint(
            request.query, request.context_hint
        ) else ""
        if not self.always_plan and not should_plan(request.query, context_hint):
            return MultiHopDecision()
        if not isinstance(evidence, (list, tuple)):
            raise ValueError("follow-up evidence must be a sequence")
        executed = {q.strip() for q in prior_queries if isinstance(q, str) and q.strip()}
        compact = []
        for item in evidence[:8]:
            if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
                continue
            compact.append({"id": item.get("id", ""), "text": item["text"][:1200]})
        if not compact:
            return MultiHopDecision()
        payload = json.dumps({"question": request.query, "context_hint": context_hint,
                              "executed_queries": sorted(executed), "evidence": compact},
                             ensure_ascii=False)
        raw = self.generator.generate([
            {"role": "system", "content": ANALYZER_FOLLOW_UP_SYSTEM if self.always_plan else FOLLOW_UP_SYSTEM},
            {"role": "user", "content": payload},
        ], ANALYZER_FOLLOW_UP_SCHEMA if self.always_plan else MULTIHOP_SCHEMA)
        if not isinstance(raw, Mapping) or raw.get("finish_reason") not in {"stop", "length"}:
            raise ValueError("multi-hop follow-up generation incomplete")
        try:
            value = json.loads(raw.get("text", ""))
        except (TypeError, ValueError):
            raise ValueError("multi-hop follow-up returned invalid JSON") from None
        if self.always_plan:
            _analyzer_resolutions(value, compact)
        if self.always_plan:
            value = {"queries": value["queries"], "continue_planning": value["continue_planning"]}
        queries, continue_planning = _generated_queries(
            value, max_queries=self.max_follow_up_queries, prior_queries=executed
        )
        evidence_text = "\n".join(item["text"] for item in compact)
        anchors = (request.query, context_hint, evidence_text)
        queries = tuple(
            cleaned for query in queries
            if (cleaned := _clean_planner_query(query))
            and _planner_query_is_usable(cleaned, anchors)
        )
        if not queries:
            return MultiHopDecision()
        return MultiHopDecision(mode="decompose", queries=queries,
                                requires_synthesis=True,
                                continue_planning=continue_planning)
