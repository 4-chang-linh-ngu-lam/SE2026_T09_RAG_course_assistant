"""Knowledge Units: document-driven evidence for question generation (§5.3 [2]).

Quiz generation walks the IDP section tree instead of retrieving per question.
Consecutive records of one source and one section path are joined until a
token budget is reached; oversized records are split at sentence boundaries.
Units are derived data keyed by document version and contain no personal data.
Exercise blocks (questions already printed in the book) are kept apart so they
are never used as knowledge (§5.7).
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from ....search.retrieval_lexical import FieldedBM25, accent_fold
from ....search.retrieval_plan import terms
from ...contracts.evidence import concat_records, sentence_cut, slice_record

KU_VERSION = "quiz-ku-1"

_TOC_DOTS_RE = re.compile(r"(?:\.\s*){5,}|(?:\.\s*){4,}\s*\d{1,4}\b")
_LEADING_SECTION_INDEX_RE = re.compile(
    r"^(?:(?:[ivxlcdm]+|\d+(?:\.\d+)*|[a-z])\s*[.)\-:]\s+)",
    re.IGNORECASE,
)
_EXERCISE_HEADING_EXACT = frozenset(
    {
        "bài tập",
        "luyện tập",
        "câu hỏi ôn tập",
        "bài tập vận dụng",
        "bài tập cuối chương",
        "câu hỏi và bài tập",
        "bài tập tự luyện",
        "bài tập củng cố",
        "ôn tập chương",
        "thực hành - bài tập",
        "exercises",
        "practice exercises",
    }
)
_EXERCISE_HEADING_RE = re.compile(
    r"^(?:bài tập|luyện tập|câu hỏi(?: và bài tập| ôn tập)?)"
    r"(?:\s+(?:cuối chương|vận dụng|tự luyện|củng cố|ôn tập|\d+))?$"
)
_GENERIC_SECTION_FOLDED = frozenset({"noi dung tai lieu"})
_TOPIC_BOILERPLATE_RE = re.compile(
    r"\b(?:on\s+tap|tong\s+hop|kiem\s+tra|de\s+thi|giua\s+ky|cuoi\s+ky|"
    r"giua\s+ki|cuoi\s+ki|hoc\s+ky|hoc\s+ki|chu\s+de|noi\s+dung|"
    r"\d+\s*phut|trac\s+nghiem|tu\s+luan)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class KnowledgeUnit:
    id: str
    document_version_id: str
    source_id: str
    section_path: tuple
    text: str
    record: dict
    token_count: int
    warnings: tuple = ()
    exercise: bool = False

    @property
    def text_sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    def evidence(self, evidence_id: str = "S1") -> dict:
        item = {"id": evidence_id, "text": self.text, "title": " > ".join(self.section_path),
                "record": self.record}
        if self.warnings:
            item["source_warnings"] = list(self.warnings)
        return item

    def summary(self) -> dict:
        return {"id": self.id, "document_version_id": self.document_version_id, "source_id": self.source_id,
                "section_path": list(self.section_path), "token_count": self.token_count,
                "text_sha256": self.text_sha256, "warnings": list(self.warnings), "exercise": self.exercise}


def _unit(record, count_tokens, document_version_id, exercise) -> KnowledgeUnit:
    path = tuple(map(str, record["section_path"]))
    text = record["text"]
    digest = hashlib.sha256("\x1f".join([KU_VERSION, document_version_id, record["source_id"],
                                         *path, text]).encode()).hexdigest()
    return KnowledgeUnit(id="ku-" + digest[:20], document_version_id=document_version_id,
                         source_id=record["source_id"], section_path=path, text=text, record=record,
                         token_count=count_tokens(text),
                         warnings=tuple(record.get("source_quality_warnings", ())), exercise=exercise)


def _split(record, count_tokens, max_tokens):
    """Split one oversized record into sentence-bounded slices under the budget."""
    pieces, start, text = [], 0, record["text"]
    while start < len(text):
        while start < len(text) and text[start].isspace():
            start += 1
        if start >= len(text):
            break
        remaining = text[start:]
        if count_tokens(remaining) <= max_tokens:
            pieces.append(slice_record(record, start, len(text)))
            break
        limit = max(16, int(len(remaining) * max_tokens / max(count_tokens(remaining), 1) * 0.95))
        cut = sentence_cut(remaining, limit)
        while cut > 16 and count_tokens(remaining[:cut]) > max_tokens:
            cut = sentence_cut(remaining, int(cut * 0.8))
        end = start + len(remaining[:cut].rstrip())
        if end <= start:
            raise ValueError("cannot_split_record_under_budget")
        pieces.append(slice_record(record, start, end))
        start = start + cut
    return pieces


def build_knowledge_units(records, *, count_tokens, max_tokens: int = 1500,
                          document_version_of=None, is_exercise=None) -> list[KnowledgeUnit]:
    """Group retrieval/IDP records into knowledge units, preserving document order.

    ``count_tokens(text) -> int`` should be the generator's tokenizer.
    ``document_version_of(record)`` defaults to ``record["document_version_id"]``
    or ``record["source_id"]``. ``is_exercise(record)`` marks printed exercises.
    """
    if type(max_tokens) is not int or max_tokens < 64:
        raise ValueError("invalid max_tokens")
    version_of = document_version_of or (lambda r: str(r.get("document_version_id") or r["source_id"]))
    exercise_of = is_exercise or (lambda r: False)
    units, group, group_key, group_tokens, seen = [], [], None, 0, set()

    def flush():
        nonlocal group, group_tokens
        if group:
            merged = concat_records(group) if len(group) > 1 else group[0]
            units.append(_unit(merged, count_tokens, group_key[0], group_key[3]))
        group, group_tokens = [], 0

    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("text"), str) or not record["text"].strip():
            continue
        record_id = record.get("id")
        if record_id is not None:
            if record_id in seen:
                continue
            seen.add(record_id)
        key = (version_of(record), record["source_id"], tuple(map(str, record["section_path"])),
               bool(exercise_of(record)))
        tokens = count_tokens(record["text"])
        parts = [record] if tokens <= max_tokens else _split(record, count_tokens, max_tokens)
        for part in parts:
            part_tokens = tokens if len(parts) == 1 else count_tokens(part["text"])
            if key != group_key or group_tokens + part_tokens > max_tokens:
                flush()
                group_key = key
            group.append(part)
            group_tokens += part_tokens
    flush()
    return units


def section_matches(unit: KnowledgeUnit, section) -> bool:
    """A matrix row's section is a label (any path element) or a path prefix."""
    path = [s.casefold().strip() for s in unit.section_path]
    if isinstance(section, str):
        return section.casefold().strip() in path
    wanted = [str(s).casefold().strip() for s in section]
    return path[:len(wanted)] == wanted


def is_exercise_record(record: dict) -> bool:
    """Return True for explicit exercise/activity records or exercise-only section headings."""
    if record.get("unit_kind") in {"exercise", "activity"}:
        return True
    path = record.get("section_path") or ()
    if not path:
        return False
    leaf = " ".join(unicodedata.normalize("NFC", str(path[-1])).casefold().split())
    if not leaf:
        return False
    cleaned = _LEADING_SECTION_INDEX_RE.sub("", leaf).strip()
    return cleaned in _EXERCISE_HEADING_EXACT or bool(_EXERCISE_HEADING_RE.fullmatch(cleaned))


def _is_exercise_heading(segment) -> bool:
    leaf = " ".join(unicodedata.normalize("NFC", str(segment)).casefold().split())
    cleaned = _LEADING_SECTION_INDEX_RE.sub("", leaf).strip()
    return bool(cleaned) and (cleaned in _EXERCISE_HEADING_EXACT or bool(_EXERCISE_HEADING_RE.fullmatch(cleaned)))


def exercise_owner_label(unit: KnowledgeUnit) -> str:
    """Label of the lesson an exercise belongs to: the nearest non-exercise heading."""
    for segment in reversed(unit.section_path):
        if not _is_exercise_heading(segment):
            return str(segment)
    return str(unit.section_path[-1]) if unit.section_path else ""


def resolve_exercise_units(units: Sequence[KnowledgeUnit], topic) -> list[KnowledgeUnit]:
    """Exercise units for a matrix row: exact section match, then accent-folded heading match.

    There is no broad fallback: a row about one lesson never receives another
    lesson's exercises.
    """
    exercises = [u for u in units if u.exercise]
    exact = [u for u in exercises if section_matches(u, topic)]
    if exact:
        return exact
    topic_text = topic if isinstance(topic, str) else " ".join(str(part) for part in topic)
    topic_fold = _norm_folded(topic_text)
    if not topic_fold:
        return []
    matched = []
    for unit in exercises:
        for segment in unit.section_path:
            seg_fold = _norm_folded(str(segment))
            if not seg_fold or seg_fold in _GENERIC_SECTION_FOLDED or _is_exercise_heading(segment):
                continue
            if topic_fold in seg_fold or (len(seg_fold) >= 4 and seg_fold in topic_fold):
                matched.append(unit)
                break
    return matched


def _is_toc_unit(unit: KnowledgeUnit) -> bool:
    folded_text = unicodedata.normalize("NFC", unit.text).casefold()
    if "mục lục" in folded_text or len(_TOC_DOTS_RE.findall(unit.text)) >= 2:
        return True
    return any("mục lục" in unicodedata.normalize("NFC", seg).casefold() for seg in unit.section_path)


def _norm_folded(text: str) -> str:
    return " ".join(accent_fold(unicodedata.normalize("NFC", text)).split())


def resolve_topic_units(
    units: Sequence[KnowledgeUnit],
    topic: str | Sequence[str],
    *,
    max_units: int | None = None,
    allow_broad_fallback: bool = True,
) -> list[KnowledgeUnit]:
    """Resolve a matrix section label or free-text teacher topic to ordered non-exercise units.

    Tiers:
    1. Exact ``section_matches`` (case-insensitive label or path prefix).
    2. Accent-folded substring / content-token match against ``section_path``.
    3. Lexical ``FieldedBM25`` (exact + accent-folded) over unit text & headings.
    4. Graceful fallback to all non-exercise non-TOC units when topic is broad/unmatched.
    """
    if max_units is not None and (type(max_units) is not int or max_units < 1):
        raise ValueError("invalid max_units")
    non_ex = [u for u in units if not u.exercise]
    if not non_ex:
        return []

    def _cap(items: list[KnowledgeUnit]) -> list[KnowledgeUnit]:
        return items[:max_units] if max_units is not None else items

    if not isinstance(topic, str):
        exact = [u for u in non_ex if section_matches(u, topic)]
        if exact:
            return _cap(exact)
        topic_text = " ".join(str(part).strip() for part in topic if str(part).strip())
    else:
        topic_text = topic.strip()
        if topic_text:
            exact = [u for u in non_ex if section_matches(u, topic_text)]
            if exact:
                return _cap(exact)

    non_toc = [u for u in non_ex if not _is_toc_unit(u)]
    fallback_pool = non_toc or non_ex
    if not topic_text:
        return _cap(fallback_pool)

    # Tier 2: accent-folded heading match.
    topic_fold = _norm_folded(topic_text)
    topic_tokens = {accent_fold(t) for t in terms(topic_text) if len(t) >= 2}
    tier2: list[KnowledgeUnit] = []
    for unit in non_ex:
        for seg in unit.section_path:
            seg_fold = _norm_folded(str(seg))
            if not seg_fold or seg_fold in _GENERIC_SECTION_FOLDED:
                continue
            seg_tokens = {accent_fold(t) for t in terms(str(seg)) if len(t) >= 2}
            if (
                topic_fold in seg_fold
                or (len(seg_fold) >= 4 and seg_fold in topic_fold)
                or (len(topic_tokens) >= 2 and topic_tokens <= seg_tokens)
            ):
                tier2.append(unit)
                break
    if tier2:
        return _cap(tier2)

    # Tier 3: FieldedBM25 over non-TOC units (falling back to all non-exercise units).
    folded_topic = _norm_folded(topic_text)
    stripped_topic = " ".join(_TOPIC_BOILERPLATE_RE.sub(" ", folded_topic).split())
    bm25_docs = [
        {"id": str(idx), "text": u.text, "section_path": list(u.section_path)}
        for idx, u in enumerate(fallback_pool)
    ]
    if bm25_docs and stripped_topic:
        exact_rank = FieldedBM25(bm25_docs, fold_accents=False)
        folded_rank = FieldedBM25(bm25_docs, fold_accents=True)
        scores: dict[int, float] = {}
        for query_variant in dict.fromkeys((topic_text, stripped_topic)):
            for doc_id, score in exact_rank.rank(query_variant):
                if score > 0:
                    idx = int(doc_id)
                    scores[idx] = scores.get(idx, 0.0) + score
            for doc_id, score in folded_rank.rank(query_variant):
                if score > 0:
                    idx = int(doc_id)
                    scores[idx] = scores.get(idx, 0.0) + score
        if scores:
            ranked_indices = sorted(scores, key=lambda idx: (-scores[idx], idx))
            return _cap([fallback_pool[idx] for idx in ranked_indices])

    # Tier 4: graceful fallback for broad review topics.
    return _cap(fallback_pool) if allow_broad_fallback else []
