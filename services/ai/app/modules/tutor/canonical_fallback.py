"""On-demand canonical document retrieval fallback for unindexed Document grants."""

from __future__ import annotations

import asyncio
import itertools
import math
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from functools import lru_cache
from threading import Event
from typing import Any
from uuid import UUID

import httpx
from rag.citations.source_quotes import (
    MAX_QUOTED_CHARS,
    MAX_SENTENCE_UNITS,
    MAX_SNIPPETS,
    MAX_SOURCE_CHARS,
    SourceBoundSchemaError,
    sentence_unit_enums,
    source_quote_enums,
)
from rag.generation.contracts.evidence import evidence_items, slice_record
from rag.indexing.canonical_text import canonical_to_markdown
from rag.retrieval.multihop import (
    interleave_multi_query_records as _rag_interleave_multi_query_records,
)
from rag.search.retrieval_lexical import accent_fold
from rag.search.retrieval_plan import terms
from starlette.concurrency import run_in_threadpool

import app.modules.indexing.corpora as corpora_mod
from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.corpora import active_corpora
from app.runtime.rag_runtime import RagRuntime

_DEFAULT_ACTIVE_CORPORA = active_corpora

_PAGE_QUERY_RE = re.compile(r"(?<!\w)(?:trang|page|tr\.)\s*(\d+)(?!\w)", re.IGNORECASE)
_VERSION_RE = re.compile(
    r"(?<!\w)(?:phiên\s+bản|phien\s+ban|version|ver\.?)\s*\d+(?!\w)", re.IGNORECASE
)
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_TOC_DOTS_RE = re.compile(r"(?:\.\s*){5,}|(?:\.\s*){4,}\s*\d{1,4}\b")
_TOC_LINE_RE = re.compile(
    r"(?m)^\s*(?:chương|phần|mục|bài|\d+(?:\.\d+)*)\b[^\n]{2,100}\s+\d{1,4}\s*$",
    re.IGNORECASE,
)
_TOC_QUERY_RE = re.compile(r"\b(?:mục\s*lục|muc\s*luc|table\s+of\s+contents)\b", re.IGNORECASE)
_NEIGHBOR_INTENT_RE = re.compile(
    r"\b(?:bài\s*tập|bai\s*tap|ví\s*dụ|vi\s*du|công\s*thức|cong\s*thuc|cách\s*giải|cach\s*giai|"
    r"chứng\s*minh|chung\s*minh|ứng\s*dụng|ung\s*dung|tính\s*chất|tinh\s*chat|"
    r"nhược\s*điểm|nhuoc\s*diem|hạn\s*chế|han\s*che|trình\s*bày|trinh\s*bay|giải\s*thích|giai\s*thich)\b",
    re.IGNORECASE,
)
# Search-only splits of formula text: "N_{0}e^{-kt}" flattens to one token
# "n0e-kt"; a space after a closed script group and the parts of compound
# terms ("e-kt" -> "e", "kt") let "N0" and "kt" match. Sources are unchanged.
_SCRIPT_GROUP_END = re.compile(r"\}(?=[^\W\d_])")
_COMPOUND_JOINER = re.compile(r"[/·^−+\-]")
_WINDOW_CHARS = 900
_HEADING_PREFIX_RE = re.compile(
    r"^\s*(?:#{1,6}\s+)?(?:chương|phần|mục|tiết|bài)\s+(?:\d+(?:\.\d+)*|[ivxlcdm]+)\b",
    re.IGNORECASE,
)
_EXPLANATORY_CUE_RE = re.compile(
    r"(?:=|:|\b(?:là|gọi\s+là|được\s+định\s+nghĩa|được\s+xác\s+định|bằng|gồm|cho\s+phép|"
    r"dùng\s+để|xác\s+định|tính\s+bằng|có\s+dạng|nghiệm|ví\s+dụ|bài\s+tập|áp\s+dụng)\b)",
    re.IGNORECASE,
)
_CHAPTER_OVERVIEW_RE = re.compile(
    r"\b(?:chương|phần|bài|giáo\s+trình|tài\s+liệu)\s+(?:này|\d+|[ivxlcdm]+)\s+"
    r"(?:sẽ\s+)?(?:trình\s+bày|giới\s+thiệu|đề\s+cập|nghiên\s+cứu|xét|bao\s+gồm|tập\s+trung)\b",
    re.IGNORECASE,
)
_SUBSTANTIVE_BODY_CUE_RE = re.compile(
    r"(?:=|\b(?:định\s+nghĩa|định\s+lý|định\s+lí|công\s+thức|chứng\s+minh|ví\s+dụ|bước\s+\d)\b)",
    re.IGNORECASE,
)
_STOP = {
    accent_fold(word)
    for word in [
        "a",
        "an",
        "the",
        "is",
        "are",
        "of",
        "in",
        "on",
        "for",
        "to",
        "and",
        "or",
        "with",
        "what",
        "how",
        "which",
        "why",
        "when",
        "where",
        "và",
        "với",
        "của",
        "là",
        "có",
        "các",
        "những",
        "một",
        "về",
        "ở",
        "cho",
        "nào",
        "gì",
        "hãy",
        "so",
        "sánh",
        "sự",
        "giữa",
        "được",
        "trong",
        "này",
        "đó",
        "khi",
        "thì",
        "mà",
        "để",
        "từ",
        "theo",
        "bao",
        "nhiêu",
        "như",
        "thế",
        "sao",
        "vì",
        "nêu",
        "cho",
        "biết",
        "em",
        "mình",
        "bạn",
        "trang",
        "page",
        "tr",
    ]
}
# Multi-word Vietnamese conversational/question-framing phrases stripped from
# the coverage denominator (so verbose or polite rephrasing does not trigger
# false zero-evidence refusals), while still kept available for BM25 scoring.
_FRAMING_PHRASES = (
    "minh dang doc",
    "em dang doc",
    "toi dang doc",
    "to dang doc",
    "theo sach giao khoa",
    "trong sach giao khoa",
    "sach giao khoa",
    "theo tai lieu",
    "trong tai lieu",
    "tai lieu lop",
    "tai lieu nay",
    "tai lieu",
    "theo sach",
    "trong sach",
    "phien ban",
    "giai thich giup",
    "giai thich lai",
    "giai thich",
    "cho minh hoi",
    "cho em hoi",
    "cho toi hoi",
    "cho hoi",
    "cho minh biet",
    "cho em biet",
    "cho biet",
    "noi ngan gon",
    "ngan gon hon",
    "ngan gon",
    "de hieu hon",
    "de hieu",
    "don gian hon",
    "don gian",
    "kho hieu",
    "chua hieu",
    "khong hieu",
    "noi lai",
    "chi tiet hon",
    "chi tiet",
    "ro hon",
    "them vi du",
    "vi du khac",
    "hoi thu",
    "tu kiem tra",
    "cu the",
    "khai niem",
    "dinh nghia",
    "y nghia",
    "vai tro",
    "tac dung",
    "nhuoc diem",
    "uu diem",
    "han che",
    "mat han che",
    "diem yeu",
    "diem manh",
    "cong thuc tinh",
    "cong thuc",
    "cach tinh",
    "cach tim",
    "lam sao",
    "lam the nao",
    "nhu the nao",
    "the nao",
    "la gi",
    "goi la",
    "trinh bay",
    "tom tat",
    "phan tich",
    "nhan xet",
    "mo ta",
    "liet ke",
    "giup minh",
    "giup em",
    "giup toi",
    "giup to",
    "huong dan minh",
    "huong dan em",
    "huong dan",
    "tro ly",
    "giao vien",
    "hoc sinh",
)
_FRAMING_PHRASES_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(p) for p in sorted(_FRAMING_PHRASES, key=len, reverse=True))
    + r")(?!\w)"
)
# Unambiguous single-word framing terms (carefully avoiding syllables that
# collide under accent folding with math/science terms such as hieu, dinh,
# phan, can, diem, de, moi, doc, ban, nhat, so, cung, lai, a).
_FRAMING_WORDS = {
    accent_fold(word)
    for word in [
        "đang",
        "giúp",
        "học",
        "t",
        "không",
        "nhé",
        "nha",
        "ơi",
        "vậy",
        "muốn",
        "nên",
        "lumi",
        "tôi",
        "viết",
        "xem",
        "nữa",
        "sgk",
        "explain",
        "define",
        "definition",
        "meaning",
        "formula",
        "describe",
        "summarize",
        "please",
        "help",
        "understand",
        "reading",
        "document",
        "version",
        "book",
        "chapter",
        "section",
    ]
}
_GENERIC_DOC_NAME = accent_fold("Tài liệu lớp học")
# Fraction of the question's content weight (IDF of folded terms, unseen
# terms counting with the highest IDF) the best window must hold for any
# non-page-matched window to be offered.
MIN_QUERY_COVERAGE = 0.25
_BIGRAM_RESCUE_COVERAGE = 0.12
_BIGRAM_WEIGHT = 0.5
_EXACT_WEIGHT = 0.25
_FRAMING_SCORE_WEIGHT = 0.25
_DOC_MATCH_BOOST = 1.15


def _page_number(page: dict, fallback: int) -> int:
    number = page.get("page_number")
    if not isinstance(number, int) or number < 1:
        number = page.get("page_id")
    return number if isinstance(number, int) and number >= 1 else fallback


def _page_titles(artifact: dict) -> dict[int, str]:
    titles: dict[int, str] = {}
    if not isinstance(artifact, dict):
        return titles
    pages = artifact.get("reader_pages")
    if not isinstance(pages, list):
        pages = artifact.get("pages")
    if not isinstance(pages, list):
        return titles
    for idx, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        num = _page_number(page, idx)
        title = page.get("title")
        if isinstance(title, str) and title.strip():
            titles[num] = title.strip()
    return titles


def _split_long(text: str, start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    """Whitespace-bounded pieces of text[start:end]; offsets exclude edge spaces."""
    pieces = []
    while start < end:
        while start < end and text[start].isspace():
            start += 1
        if start >= end:
            break
        stop = min(end, start + max_chars)
        if stop < end:
            cut = text.rfind("\n", start, stop)
            if cut <= start + max_chars // 3:
                cut = text.rfind(" ", start, stop)
            if cut > start + max_chars // 3:
                stop = cut
        piece_end = stop
        while piece_end > start and text[piece_end - 1].isspace():
            piece_end -= 1
        if piece_end > start:
            pieces.append((start, piece_end))
        start = max(stop, start + 1)
    return pieces


def _windows_in_text(text: str, max_chars: int = _WINDOW_CHARS) -> list[tuple[int, int]]:
    """Overlapping block windows as exact (start, end) offsets within ``text``.

    Units follow the ``\\n\\n`` block boundaries produced by ``canonical_to_markdown``;
    consecutive windows share one unit so an answer split across a boundary stays whole.
    """
    units: list[tuple[int, int]] = []
    position = 0
    for sep in re.finditer(r"\n\n", text):
        seg_start, seg_end = position, sep.start()
        position = sep.end()
        while seg_start < seg_end and text[seg_start].isspace():
            seg_start += 1
        while seg_end > seg_start and text[seg_end - 1].isspace():
            seg_end -= 1
        if seg_start >= seg_end:
            continue
        if seg_end - seg_start <= max_chars:
            units.append((seg_start, seg_end))
        else:
            units.extend(_split_long(text, seg_start, seg_end, max_chars))
    seg_start, seg_end = position, len(text)
    while seg_start < seg_end and text[seg_start].isspace():
        seg_start += 1
    while seg_end > seg_start and text[seg_end - 1].isspace():
        seg_end -= 1
    if seg_start < seg_end:
        if seg_end - seg_start <= max_chars:
            units.append((seg_start, seg_end))
        else:
            units.extend(_split_long(text, seg_start, seg_end, max_chars))

    windows: list[tuple[int, int]] = []
    i = 0
    while i < len(units):
        j = i
        while j + 1 < len(units) and units[j + 1][1] - units[i][0] <= max_chars:
            j += 1
        windows.append((units[i][0], units[j][1]))
        if j + 1 >= len(units):
            break
        i = j if j > i else j + 1
    return windows


def _section_at_offset(sections: list[tuple[int, str]], offset: int) -> str | None:
    matched: str | None = None
    for sec_start, title in sections:
        if sec_start <= offset:
            matched = title
        else:
            break
    return matched


# Same filter as Document's figure endpoint (services/document/.../versions/figures.py):
# only these blocks can be rendered (a PDF crop by bbox, or a stored extracted picture),
# so only these may be offered to a quiz item.
_FIGURE_BLOCK_TYPES = frozenset({"Picture", "PictureGroup", "Diagram", "Chart"})
_MIN_FIGURE_SIDE = 40.0
# Figures offered with one evidence record (quiz items show at most a few of them).
_MAX_FIGURES_PER_RECORD = 6
# Safety bound on the index only; a DOCX is a single "page" and may hold many pictures.
_MAX_INDEXED_FIGURES_PER_PAGE = 500


def _figure_text(value: object, limit: int) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, str) else ""


def _has_stored_picture(block: dict) -> bool:
    """A DOCX/Markdown/HTML picture has no page bbox but a file stored under the version's ``assets/``."""
    for raw in block.get("asset_paths") or ():
        if not isinstance(raw, str):
            continue
        parts = raw.replace("\\", "/").split("/")
        if "assets" in parts and parts[-1] and all(p not in ("", ".", "..") for p in parts[parts.index("assets") + 1 :]):
            return True
    return False


def _figure_anchors(page_ranges: list[dict] | None) -> dict[str, list[list[int]]]:
    """Projected-text spans that belong to each figure.

    The projection puts a figure's printed caption under the figure's own ``block_id`` and
    marks body text that refers to a figure ("như hình bên", "xem Hình 2.3") with
    ``figure_refs``. Evidence overlapping one of these spans is about that figure.
    """
    anchors: dict[str, list[list[int]]] = {}
    for entry in page_ranges or ():
        for block in entry.get("blocks") or () if isinstance(entry, dict) else ():
            start, end = block.get("start"), block.get("end")
            if not (isinstance(start, int) and isinstance(end, int) and end > start):
                continue
            owners = list(block.get("figure_refs") or ())
            if block.get("figure_caption") and isinstance(block.get("block_id"), str):
                owners.append(block["block_id"])
            for owner in owners:
                if isinstance(owner, str) and owner:
                    anchors.setdefault(owner, []).append([start, end])
    return anchors


def figures_for_spans(figures: list[dict] | tuple, spans: list[tuple[int, int]]) -> list[dict]:
    """Figures that belong with evidence covering ``spans`` on the figures' page.

    A figure anchored in the text (caption or reference) goes with evidence overlapping
    an anchor. A figure with a page position (``paged``: PDF/PPTX bbox) also goes with any
    evidence of its page, as before. A figure without a page position (DOCX/HTML, where
    the whole file is one "page") goes only where it is anchored: by page it would attach
    every picture of the file to every passage.
    """
    anchored: list[dict] = []
    by_page: list[dict] = []
    for fig in figures or ():
        if not isinstance(fig, dict):
            continue
        hit = any(
            max(a_start, s_start) < min(a_end, s_end)
            for a_start, a_end in (fig.get("anchors") or ())
            for s_start, s_end in spans
        )
        if hit:
            anchored.append(fig)
        elif fig.get("paged", True):
            by_page.append(fig)
    return (anchored + by_page)[:_MAX_FIGURES_PER_RECORD]


def _page_figures(
    grant: ActiveGrant, artifact: dict, page_ranges: list[dict] | None = None
) -> dict[int, list[dict]]:
    """Renderable figure blocks per page, as references (never image bytes)."""
    if page_ranges is None:
        _, page_ranges = canonical_to_markdown(artifact)
    anchors = _figure_anchors(page_ranges)
    by_page: dict[int, list[dict]] = {}
    for index, page in enumerate(artifact.get("pages") or [], start=1):
        if not isinstance(page, dict):
            continue
        number = _page_number(page, index)
        for block in page.get("blocks") or []:
            if not isinstance(block, dict) or block.get("type") not in _FIGURE_BLOCK_TYPES:
                continue
            if block.get("excluded") or block.get("excluded_from_content"):
                continue
            if block.get("figure_kind") == "decorative":
                continue
            block_id, box = block.get("block_id"), block.get("bbox")
            if not isinstance(block_id, str) or not block_id:
                continue
            paged = isinstance(box, (list, tuple)) and len(box) == 4
            if paged:
                try:
                    x1, y1, x2, y2 = (float(v) for v in box)
                except (TypeError, ValueError):
                    continue
                if x2 - x1 < _MIN_FIGURE_SIDE or y2 - y1 < _MIN_FIGURE_SIDE:
                    continue
            elif not _has_stored_picture(block):
                continue
            figures = by_page.setdefault(number, [])
            if len(figures) < _MAX_INDEXED_FIGURES_PER_PAGE:
                figures.append(
                    {
                        "document_id": str(grant.document_id),
                        "document_version_id": str(grant.document_version_id),
                        "block_id": block_id,
                        "page": number,
                        "caption": _figure_text(block.get("caption"), 300),
                        "description": _figure_text(block.get("description"), 400),
                        "paged": paged,
                        "anchors": [list(span) for span in anchors.get(block_id, ())],
                    }
                )
    return by_page


def figure_index_from_records(records: list[dict]) -> dict[str, Any]:
    """Build compact ``{by_page, page_ranges}`` metadata from parsed canonical records."""
    by_page: dict[int, list[dict]] = {}
    seen_figs: set[tuple[int, str, str]] = set()
    bounds_by_page: dict[int, list[int]] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        for span in record.get("source_spans") or ():
            if not isinstance(span, dict):
                continue
            page_num = span.get("page")
            start = span.get("source_start")
            end = span.get("source_end")
            if (
                isinstance(page_num, int)
                and isinstance(start, int)
                and isinstance(end, int)
                and end > start
            ):
                pair = bounds_by_page.get(page_num)
                if pair is None:
                    bounds_by_page[page_num] = [start, end]
                else:
                    pair[0] = min(pair[0], start)
                    pair[1] = max(pair[1], end)
        for fig in record.get("figures") or ():
            if not isinstance(fig, dict):
                continue
            page_num = fig.get("page")
            version_id = fig.get("document_version_id")
            block_id = fig.get("block_id")
            if (
                not isinstance(page_num, int)
                or not isinstance(version_id, str)
                or not isinstance(block_id, str)
                or not version_id
                or not block_id
            ):
                continue
            key = (page_num, version_id, block_id)
            if key in seen_figs:
                continue
            seen_figs.add(key)
            bucket = by_page.setdefault(page_num, [])
            if len(bucket) < _MAX_INDEXED_FIGURES_PER_PAGE:
                bucket.append(dict(fig))
    if not by_page:
        return {}
    page_ranges = [
        {"page": page_num, "start": bounds[0], "end": bounds[1]}
        for page_num, bounds in sorted(bounds_by_page.items())
    ]
    return {"by_page": by_page, "page_ranges": page_ranges}


def figure_index_from_artifact(grant: ActiveGrant, artifact: dict) -> dict[str, Any]:
    """Build compact ``{by_page, page_ranges}`` metadata from one Canonical JSON artifact."""
    if not isinstance(artifact, dict):
        return {}
    _, raw_ranges = canonical_to_markdown(artifact)
    by_page = _page_figures(grant, artifact, raw_ranges)
    if not by_page:
        return {}
    page_ranges = [
        {"page": entry["page"], "start": entry["start"], "end": entry["end"]}
        for entry in (raw_ranges or ())
        if isinstance(entry, dict)
        and isinstance(entry.get("page"), int)
        and isinstance(entry.get("start"), int)
        and isinstance(entry.get("end"), int)
        and entry["end"] > entry["start"]
    ]
    return {"by_page": by_page, "page_ranges": page_ranges}


def parse_canonical_records(
    grant: ActiveGrant, artifact: dict, *, document_name: str | None = None
) -> list[dict]:
    """Convert Document canonical JSON into evidence_items-compatible records."""
    doc_name = document_name or "Tài liệu lớp học"
    full_text, page_ranges = canonical_to_markdown(artifact)
    if not page_ranges:
        return []
    titles = _page_titles(artifact)
    figures_by_page = _page_figures(grant, artifact, page_ranges)
    sections = sorted(
        (sec["start"], sec["title"])
        for entry in page_ranges
        for sec in entry.get("sections") or ()
        if isinstance(sec.get("start"), int) and isinstance(sec.get("title"), str)
    )
    records: list[dict] = []
    for entry in page_ranges:
        page_num = entry["page"]
        page_start = entry["start"]
        page_end = entry["end"]
        page_text = full_text[page_start:page_end]
        page_title = titles.get(page_num) or f"Trang {page_num}"
        for rel_start, rel_end in _windows_in_text(page_text):
            doc_start = page_start + rel_start
            doc_end = page_start + rel_end
            chunk = full_text[doc_start:doc_end]
            section_label = _section_at_offset(sections, doc_start) or page_title
            records.append(
                {
                    "source_id": grant.source_id,
                    "document_name": doc_name,
                    "page": page_num,
                    "section_path": [doc_name, section_label],
                    "text": chunk,
                    "source_spans": [
                        {
                            "start": 0,
                            "end": len(chunk),
                            "source_start": doc_start,
                            "source_end": doc_end,
                            "page": page_num,
                        }
                    ],
                    **(
                        {"figures": [dict(f) for f in attached]}
                        if (attached := figures_for_spans(figures_by_page.get(page_num) or (), [(doc_start, doc_end)]))
                        else {}
                    ),
                }
            )
    return records


def _search_terms(text: str) -> tuple[list[str], list[str], list[str]]:
    """(folded unigrams, folded syllable bigrams, exact unigrams).

    NFKC first, so typed subscripts/superscripts and letterlike symbols
    (N₀, x², ℝ) match the flattened LaTeX of the source (N_{0} -> n0).
    """
    text = _SCRIPT_GROUP_END.sub("} ", unicodedata.normalize("NFKC", text))
    exact = []
    for term in terms(text):
        exact.append(term)
        parts = [part for part in _COMPOUND_JOINER.split(term) if part]
        if len(parts) > 1:
            exact.extend(parts)
    folded = [accent_fold(term) for term in exact]
    bigrams = [f"{a} {b}" for a, b in itertools.pairwise(folded)]
    return folded, bigrams, exact


def clear_canonical_term_cache() -> None:
    """Clear process-local canonical term stats (for example after grant revocation)."""
    _record_term_stats.cache_clear()


@lru_cache(maxsize=4096)
def _record_term_stats(
    text: str,
) -> tuple[
    tuple[tuple[tuple[str, int], ...], int],
    tuple[tuple[tuple[str, int], ...], int],
    tuple[tuple[tuple[str, int], ...], int],
]:
    folded_seq, bigram_seq, exact_seq = _search_terms(text)
    return (
        (tuple(Counter(folded_seq).items()), len(folded_seq)),
        (tuple(Counter(bigram_seq).items()), len(bigram_seq)),
        (tuple(Counter(exact_seq).items()), len(exact_seq)),
    )


class _Bm25:
    def __init__(
        self,
        documents: list[list[str]] | None = None,
        *,
        counts: list[dict[str, int]] | None = None,
        lengths: list[int] | None = None,
    ):
        if counts is not None and lengths is not None:
            self.counts = counts
            self.lengths = lengths
        else:
            docs = documents or []
            self.counts = [dict(Counter(doc)) for doc in docs]
            self.lengths = [len(doc) for doc in docs]
        self.average = sum(self.lengths) / max(1, len(self.lengths))
        self.df: Counter = Counter()
        for row in self.counts:
            self.df.update(row.keys())
        self.n = len(self.counts)

    @classmethod
    def from_precounted(cls, docs: list[tuple[tuple[tuple[str, int], ...], int]]) -> _Bm25:
        return cls(
            counts=[dict(items) for items, _ in docs],
            lengths=[length for _, length in docs],
        )

    def idf(self, term: str) -> float:
        hits = self.df.get(term, 0)
        return math.log(1 + (self.n - hits + 0.5) / (hits + 0.5))

    def score(self, index: int, query: set[str]) -> float:
        row, length = self.counts[index], self.lengths[index]
        eff_length = max(float(length), 0.5 * max(self.average, 1.0))
        total = 0.0
        for term in query:
            tf = row.get(term)
            if tf:
                total += (
                    self.idf(term)
                    * tf
                    * 2.2
                    / (tf + 1.2 * (0.25 + 0.75 * eff_length / max(self.average, 1.0)))
                )
        return total


def _overlaps(a: dict, b: dict) -> bool:
    if a.get("source_id") != b.get("source_id") or a.get("page") != b.get("page"):
        return False

    def extent(record: dict) -> tuple[int, int] | None:
        spans = [s for s in record.get("source_spans") or [] if isinstance(s, dict)]
        try:
            return min(s["source_start"] for s in spans), max(s["source_end"] for s in spans)
        except (KeyError, TypeError, ValueError):
            return None

    ea, eb = extent(a), extent(b)
    if ea is None or eb is None:
        return False
    shared = min(ea[1], eb[1]) - max(ea[0], eb[0])
    return shared > 0.5 * min(ea[1] - ea[0], eb[1] - eb[0])


def _strip_framing_text(text: str) -> str:
    cleaned = _VERSION_RE.sub(" ", text)
    folded = accent_fold(unicodedata.normalize("NFKC", cleaned))
    return _FRAMING_PHRASES_RE.sub(" ", folded)


def _matched_doc_context(records: list[dict], question: str) -> tuple[set[str], set[str]]:
    """Detect class document titles referenced in the question.

    Returns ``(matched_source_ids, matched_title_terms)`` so title words from
    prompts like "Mình đang đọc SGK Toán 10 trích 5 trang (VL test)..." boost
    that document instead of penalizing body-text query coverage.
    """
    q_folded = _search_terms(question)[0]
    if not q_folded:
        return set(), set()
    q_set = set(q_folded)
    q_joined = f" {' '.join(q_folded)} "
    seen: set[tuple[str, str]] = set()
    matched_sources: set[str] = set()
    title_tokens: set[str] = set()
    for record in records:
        doc_name = record.get("document_name")
        source_id = record.get("source_id")
        if not isinstance(doc_name, str) or not doc_name.strip() or not isinstance(source_id, str):
            continue
        if accent_fold(doc_name.strip()) == _GENERIC_DOC_NAME:
            continue
        key = (source_id, doc_name)
        if key in seen:
            continue
        seen.add(key)
        doc_folded = [t for t in _search_terms(doc_name)[0] if t not in _STOP]
        if not doc_folded:
            continue
        doc_joined = f" {' '.join(doc_folded)} "
        overlap = set(doc_folded) & q_set
        if doc_joined in q_joined or (
            len(doc_folded) >= 2
            and len(overlap) >= 2
            and len(overlap) / len(set(doc_folded)) >= 0.5
        ):
            matched_sources.add(source_id)
            title_tokens.update(overlap)
    return matched_sources, title_tokens


def _is_toc_like(text: str) -> bool:
    if not text:
        return False
    folded = accent_fold(text)
    if "muc luc" in folded or "table of contents" in folded:
        return True
    if len(_TOC_DOTS_RE.findall(text)) >= 2:
        return True
    return len(_TOC_LINE_RE.findall(text)) >= 4


def _is_heading_only(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped or len(stripped) >= 120 or "\n" in stripped:
        return False
    if _EXPLANATORY_CUE_RE.search(stripped):
        return False
    if _HEADING_PREFIX_RE.match(stripped):
        return True
    words = stripped.split()
    return len(words) <= 12 and not stripped.endswith((".", "!", "?"))


def _is_chapter_overview_like(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped or len(stripped) >= 350:
        return False
    if _SUBSTANTIVE_BODY_CUE_RE.search(stripped):
        return False
    return bool(_CHAPTER_OVERVIEW_RE.search(stripped))


def _passes_coverage_gate(
    rows: list[tuple[dict, bool, float, float, bool]], min_coverage: float
) -> bool:
    best = max((coverage for _, _, coverage, score, _ in rows if score > 0), default=0.0)
    if best >= min_coverage:
        return True
    best_bigram = max(
        (coverage for _, _, coverage, score, has_bg in rows if score > 0 and has_bg),
        default=0.0,
    )
    return best_bigram >= _BIGRAM_RESCUE_COVERAGE


def rank_canonical_scope(
    record_sets: list[list[dict]],
    question: str,
    *,
    per_source: int = 4,
    limit: int = 10,
    min_coverage: float = MIN_QUERY_COVERAGE,
) -> list[dict]:
    """Rank canonical windows of several documents with one shared BM25.

    Scores are comparable across the class's documents because all windows
    share one collection. Windows on a page the question names come first.
    Other windows are offered only when the best one holds at least
    ``min_coverage`` of the question's topic weight (or matches a topic
    bigram with at least ``_BIGRAM_RESCUE_COVERAGE``); this rejects questions
    unrelated to the class material without falsely dropping verbose or
    conversational rephrasings.
    """
    rows = _score_scope(record_sets, question)
    gate_ok = _passes_coverage_gate(rows, min_coverage)
    scored = [
        (on_page, score, -index, record)
        for index, (record, on_page, _, score, _) in enumerate(rows)
        if on_page or (gate_ok and score > 0)
    ]
    scored.sort(key=lambda item: item[:3], reverse=True)

    next_in_doc: dict[int, dict] = {}
    for records in record_sets:
        for idx in range(len(records) - 1):
            cur, nxt = records[idx], records[idx + 1]
            if cur.get("source_id") == nxt.get("source_id"):
                next_in_doc[id(cur)] = nxt

    kept: list[dict] = []
    per: Counter = Counter()
    for _, _, _, record in scored:
        if per[record["source_id"]] >= per_source:
            continue
        if any(_overlaps(record, other) for other in kept):
            continue
        kept.append(record)
        per[record["source_id"]] += 1
        if len(kept) >= limit:
            break

    if (
        kept
        and len(kept) < limit
        and (_NEIGHBOR_INTENT_RE.search(question) or len(kept[0].get("text", "")) < 260)
    ):
        neighbors: list[dict] = []
        neighbor_cap = per_source + 2
        for seed in kept[:2]:
            if len(kept) + len(neighbors) >= limit:
                break
            nxt = next_in_doc.get(id(seed))
            if nxt is None:
                continue
            sid = nxt["source_id"]
            if per[sid] >= neighbor_cap:
                continue
            seed_page = seed.get("page")
            nxt_page = nxt.get("page")
            if (
                isinstance(seed_page, int)
                and isinstance(nxt_page, int)
                and nxt_page > seed_page + 1
            ):
                continue
            if _is_toc_like(nxt.get("text", "")):
                continue
            if any(_overlaps(nxt, other) for other in (*kept, *neighbors)):
                continue
            neighbors.append(nxt)
            per[sid] += 1
        if neighbors:
            kept = [*kept[:2], *neighbors, *kept[2:]][:limit]
    return kept


def _score_scope(
    record_sets: list[list[dict]], question: str
) -> list[tuple[dict, bool, float, float, bool]]:
    """(record, on a requested page, query coverage, score, has_topic_bigram) for every window."""
    records = [record for records in record_sets for record in records]
    if not records:
        return []
    requested_pages = {int(m) for m in _PAGE_QUERY_RE.findall(question)}
    analysed = [_record_term_stats(record["text"]) for record in records]
    folded = _Bm25.from_precounted([a[0] for a in analysed])
    bigram = _Bm25.from_precounted([a[1] for a in analysed])
    exact = _Bm25.from_precounted([a[2] for a in analysed])

    clean_q = _VERSION_RE.sub(" ", question)
    q_folded, q_bigrams, q_exact = _search_terms(clean_q)
    q_content = {term for term in q_folded if term not in _STOP}

    matched_sources, doc_title_terms = _matched_doc_context(records, clean_q)
    stripped_folded = _search_terms(_strip_framing_text(clean_q))[0]
    base_topic = {t for t in stripped_folded if t not in _STOP and t not in _FRAMING_WORDS}
    without_doc = base_topic - doc_title_terms
    coverage_terms = without_doc or base_topic or q_content
    framing_terms = q_content - coverage_terms

    q_bigram_set = {bg for bg in q_bigrams if not all(part in _STOP for part in bg.split(" "))}
    topic_bigrams = {
        bg
        for bg in q_bigram_set
        if all(part in coverage_terms for part in bg.split(" ")) and bigram.df.get(bg, 0) > 0
    }
    q_exact_set = {term for term in q_exact if accent_fold(term) in coverage_terms}
    max_idf = math.log(1 + (folded.n + 0.5) / 0.5)
    weights = {
        term: (folded.idf(term) if folded.df.get(term) else max_idf) for term in coverage_terms
    }
    total_weight = sum(weights.values())

    wants_toc = bool(_TOC_QUERY_RE.search(question))
    scored = []
    for index, record in enumerate(records):
        row = folded.counts[index]
        bg_row = bigram.counts[index]
        coverage = (
            sum(w for term, w in weights.items() if term in row) / total_weight
            if total_weight
            else 0.0
        )
        score = (
            folded.score(index, coverage_terms)
            + _FRAMING_SCORE_WEIGHT * folded.score(index, framing_terms)
            + _BIGRAM_WEIGHT * bigram.score(index, q_bigram_set)
            + _EXACT_WEIGHT * exact.score(index, q_exact_set)
        )
        if score > 0 and record.get("source_id") in matched_sources:
            score *= _DOC_MATCH_BOOST
        on_page = record.get("page") in requested_pages
        text = record.get("text", "")
        if score > 0 and not on_page and not wants_toc:
            if _is_toc_like(text):
                score *= 0.15
            elif _is_heading_only(text):
                score *= 0.20
            elif _is_chapter_overview_like(text):
                score *= 0.40
            elif len(text) >= 140:
                score *= 1.12
        has_topic_bigram = any(bg in bg_row for bg in topic_bigrams)
        scored.append((record, on_page, coverage, score, has_topic_bigram))
    return scored


_RRF_K = 60


def _insert_or_upgrade_fused(
    kept: list[dict],
    per: Counter,
    record: dict,
    *,
    per_source: int,
) -> bool:
    """Append non-overlapping record or upgrade an overlapping weaker slice in place."""
    overlap_idx = next(
        (idx for idx, other in enumerate(kept) if _overlaps(record, other)),
        None,
    )
    if overlap_idx is not None:
        existing = kept[overlap_idx]
        merged_arms = sorted(
            set(existing.get("_retrieval_arms") or ()) | set(record.get("_retrieval_arms") or ())
        )
        ex_cids = existing.get("child_ids") or ()
        rec_cids = record.get("child_ids") or ()
        is_richer = (
            existing.get("source_id") == record.get("source_id")
            and (
                len(rec_cids) > len(ex_cids)
                or (
                    len(rec_cids) == len(ex_cids)
                    and len(record.get("text", "")) > len(existing.get("text", ""))
                    and record.get("level") == "contextualized"
                    and existing.get("level") != "contextualized"
                )
            )
            and not any(_overlaps(record, other) for pos, other in enumerate(kept) if pos != overlap_idx)
        )
        base = dict(record if is_richer else existing)
        if merged_arms:
            base["_retrieval_arms"] = merged_arms
        for meta_key in ("_dense_score", "_compat_profile_id"):
            if meta_key not in base:
                fallback_val = existing.get(meta_key) if is_richer else record.get(meta_key)
                if fallback_val is not None:
                    base[meta_key] = fallback_val
        kept[overlap_idx] = base
        return False

    sid = record["source_id"]
    if per[sid] >= per_source:
        return False
    kept.append(record)
    per[sid] += 1
    return True


def fuse_ranked_lists(
    ranked_lists: list[list[dict]],
    question: str,
    *,
    per_source: int = 6,
    limit: int = 10,
    min_coverage: float = MIN_QUERY_COVERAGE,
    indexed_sources: set[str] | frozenset[str] = frozenset(),
) -> list[dict]:
    """Merge per-document rankings into one class-wide order.

    Each document's retriever ranks only its own text, so its scores are not
    comparable with another document's. However, documents embedded with the
    same ``compatibility_profile_id`` share a vector space, so their dense
    cosine scores are directly comparable and act as a cross-document dense arm
    alongside shared BM25 RRF. Unindexed lexical pools whose best coverage falls
    below ``min_coverage`` (and have no requested page) are rejected, while
    hits from already-indexed dense/hybrid retrievers are preserved so
    multi-document classes do not lose semantic paraphrase matches.
    """
    pool: list[dict] = []
    own_rank: list[int] = []
    for records in ranked_lists:
        for rank, record in enumerate(records):
            pool.append(record)
            own_rank.append(rank)
    if not pool:
        return []

    # Build comparable cross-document dense ranks per compatibility_profile_id when >= 2 sources share one.
    dense_rank: dict[int, int] = {}
    by_compat: dict[str, list[int]] = {}
    for idx, rec in enumerate(pool):
        cid = rec.get("_compat_profile_id")
        dscore = rec.get("_dense_score")
        if (
            isinstance(cid, str)
            and cid
            and isinstance(dscore, (int, float))
            and not isinstance(dscore, bool)
            and math.isfinite(dscore)
        ):
            by_compat.setdefault(cid, []).append(idx)
    for idxs in by_compat.values():
        distinct_sources = {pool[i].get("source_id") for i in idxs if pool[i].get("source_id")}
        if len(distinct_sources) >= 2:
            ordered = sorted(idxs, key=lambda i: (-float(pool[i]["_dense_score"]), own_rank[i], i))
            for r, idx in enumerate(ordered):
                dense_rank[idx] = r

    rows = _score_scope([pool], question)
    if not _passes_coverage_gate(rows, min_coverage) and not any(
        on_page for _, on_page, _, _, _ in rows
    ):
        if not indexed_sources:
            return []
        indexed_indices = sorted(
            (i for i, rec in enumerate(pool) if rec.get("source_id") in indexed_sources),
            key=lambda i: (0 if i in dense_rank else 1, dense_rank.get(i, 0), own_rank[i], i),
        )
        kept: list[dict] = []
        per: Counter = Counter()
        for index in indexed_indices:
            _insert_or_upgrade_fused(kept, per, pool[index], per_source=per_source)
            if len(kept) >= limit:
                break
        return kept
    shared_order = sorted(range(len(rows)), key=lambda i: (not rows[i][1], -rows[i][3], i))
    shared_rank = {index: rank for rank, index in enumerate(shared_order)}
    fused = sorted(
        range(len(pool)),
        key=lambda i: (
            not rows[i][1],
            -(
                1 / (_RRF_K + own_rank[i])
                + 1 / (_RRF_K + shared_rank[i])
                + (1 / (_RRF_K + dense_rank[i]) if i in dense_rank else 0.0)
            ),
            i,
        ),
    )
    kept: list[dict] = []
    per: Counter = Counter()
    for index in fused:
        _insert_or_upgrade_fused(kept, per, pool[index], per_source=per_source)
        if len(kept) >= limit:
            break
    return kept


def fuse_multi_query_records(
    query_results: list[list[dict]],
    *,
    per_source: int = 6,
    limit: int = 10,
) -> list[dict]:
    """Fuse already-gated rankings from multiple expanded queries via RRF."""
    scores: dict[tuple, float] = {}
    records_by_key: dict[tuple, dict] = {}
    first_seen: dict[tuple, int] = {}
    order = 0
    for records in query_results:
        for rank, record in enumerate(records):
            key = (record.get("source_id"), record.get("page"), record.get("text", ""))
            if key not in records_by_key:
                records_by_key[key] = record
                first_seen[key] = order
                order += 1
            scores[key] = scores.get(key, 0.0) + 1.0 / (_RRF_K + rank)
    ranked_keys = sorted(scores, key=lambda k: (-scores[k], first_seen[k]))
    kept: list[dict] = []
    per: Counter = Counter()
    for key in ranked_keys:
        record = records_by_key[key]
        sid = record["source_id"]
        if per[sid] >= per_source:
            continue
        if any(_overlaps(record, other) for other in kept):
            continue
        kept.append(record)
        per[sid] += 1
        if len(kept) >= limit:
            break
    return kept


def interleave_multi_query_records(
    query_results: list[list[dict]],
    *,
    per_source: int = 6,
    limit: int = 10,
) -> list[dict]:
    """Interleave already-gated per-query rankings round-robin across query facets."""
    return _rag_interleave_multi_query_records(
        query_results,
        per_source=per_source,
        limit=limit,
        overlaps_fn=_overlaps,
    )


def rank_canonical_records(records: list[dict], question: str, limit: int = 4) -> list[dict]:
    """Rank one document's canonical windows (see ``rank_canonical_scope``)."""
    return rank_canonical_scope([records], question, per_source=limit, limit=limit)


def resolve_canonical_page(
    records: list[dict], quote: str | None = None, spans: list[dict] | tuple = ()
) -> int | None:
    """Resolve 1-based page number from span metadata or canonical chunk records."""
    for span in spans or ():
        if isinstance(span, dict) and isinstance(span.get("page"), int):
            return span["page"]
    if not records:
        return None
    if isinstance(quote, str) and quote.strip():
        clean_quote = quote.strip()
        for record in records:
            if clean_quote in record.get("text", ""):
                return record.get("page")
        norm_quote = " ".join(clean_quote.split()).lower()
        for record in records:
            norm_text = " ".join(record.get("text", "").split()).lower()
            if norm_quote in norm_text:
                return record.get("page")
        q_tokens = {tok for tok in _TOKEN_RE.findall(norm_quote) if len(tok) >= 2}
        if q_tokens:
            best_page = None
            best_ratio = 0.0
            for record in records:
                text_lower = record.get("text", "").lower()
                matched = sum(1 for tok in q_tokens if tok in text_lower)
                ratio = matched / len(q_tokens)
                if ratio >= 0.5 and ratio > best_ratio:
                    best_ratio = ratio
                    best_page = record.get("page")
            if best_page is not None:
                return best_page
    return None


# Units the chunker never splits: display math, inline math, LaTeX environments,
# code fences and GFM table blocks. Evidence windows may drop them but never cut inside one.
_ATOM_RE = re.compile(
    r"\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\begin\{([A-Za-z*]+)\}[\s\S]+?\\end\{\1\}|"
    r"(?<!\\)(?P<_bs>(?:\\\\)*)\$(?!\$)(?:\\[^\n]|[^$\\\n])+?\$|"
    r"```[\s\S]*?```|(?:^[ \t]*\|.*\|[ \t]*(?:\n|$)){2,}",
    re.MULTILINE,
)
_MIN_ATOM_SAFE_CHARS = 40


def _atom_safe_bounds(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Shrink ``[start, end)`` so it never begins or ends inside an atomic unit."""
    for match in _ATOM_RE.finditer(text):
        a = match.start() + len(match.group("_bs") or "")
        b = match.end()
        if a >= end:
            break
        if a < start < b:
            start = b
        if a < end < b:
            end = a
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if end - start >= _MIN_ATOM_SAFE_CHARS else None


def _best_window_slice(text: str, query_terms: set[str], cap: int) -> tuple[int, int] | None:
    if not query_terms or len(text) <= cap:
        return None
    matches = [
        (m.start(), m.end())
        for m in _TOKEN_RE.finditer(text)
        if accent_fold(m.group(0)) in query_terms
    ]
    if not matches:
        return None
    best_center = matches[0][0]
    best_count = 0
    left = 0
    for right in range(len(matches)):
        while matches[right][1] - matches[left][0] > cap:
            left += 1
        count = right - left + 1
        if count > best_count:
            best_count = count
            best_center = (matches[left][0] + matches[right][1]) // 2
    start = max(0, best_center - cap // 2)
    end = min(len(text), start + cap)
    start = max(0, end - cap)
    if start > 0:
        space = text.find(" ", start, min(len(text), start + 40))
        if space != -1:
            start = space + 1
    if end < len(text):
        space = text.rfind(" ", max(start + cap // 3, end - 40), end)
        if space > start:
            end = space
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return _atom_safe_bounds(text, start, end) if end > start else None


def _prefix_slice(text: str, cap: int) -> tuple[int, int] | None:
    end = min(len(text), cap)
    if end < len(text):
        space = text.rfind(" ", max(cap // 3, end - 40), end)
        if space > 0:
            end = space
    return _atom_safe_bounds(text, 0, end)


def _seed_window_slice(record: dict, cap: int) -> tuple[int, int] | None:
    """Slice centered on primary seed span so expanded neighbors never evict top seeds."""
    text = record.get("text", "")
    span = record.get("_seed_char_span")
    if (
        len(text) <= cap
        or not isinstance(span, (list, tuple))
        or len(span) != 2
    ):
        return None
    s_a, s_b = span
    if type(s_a) is not int or type(s_b) is not int or not 0 <= s_a < s_b <= len(text):
        return None
    if s_b - s_a <= cap:
        center = (s_a + s_b) // 2
        start = max(0, center - cap // 2)
        end = min(len(text), start + cap)
        start = max(0, end - cap)
        if start > s_a:
            start = s_a
            end = min(len(text), start + cap)
        elif end < s_b:
            end = s_b
            start = max(0, end - cap)
    else:
        start = s_a
        end = min(len(text), s_a + cap)
    if start > 0:
        space = text.find(" ", start, min(s_a, start + 40))
        if space != -1 and space + 1 <= s_a:
            start = space + 1
    if end < len(text):
        space = text.rfind(" ", max(s_b, end - 40), end)
        if space >= s_b and space > start:
            end = space
    bounds = _atom_safe_bounds(text, start, end) if end > start else None
    if bounds is None or max(bounds[0], s_a) >= min(bounds[1], s_b):
        return None
    return bounds


def _candidate_records(record: dict, q_terms: set[str]):
    yield record
    text = record.get("text", "")
    text_len = len(text)
    seen_slices: set[tuple[int, int]] = set()
    for cap in (1200, 1000, 850, 650, 450, 300):
        if text_len > cap:
            seed_sl = _seed_window_slice(record, cap)
            if seed_sl is not None and seed_sl not in seen_slices:
                seen_slices.add(seed_sl)
                try:
                    yield slice_record(record, seed_sl[0], seed_sl[1])
                except ValueError:
                    pass
            focused = _best_window_slice(text, q_terms, cap)
            if focused is not None and focused[0] > 0 and focused not in seen_slices:
                seen_slices.add(focused)
                try:
                    yield slice_record(record, focused[0], focused[1])
                except ValueError:
                    pass
            prefix = _prefix_slice(text, cap)
            if prefix is None or prefix in seen_slices:
                continue
            seen_slices.add(prefix)
            try:
                yield slice_record(record, prefix[0], prefix[1])
            except ValueError:
                continue


def fit_quotable_evidence(
    records: list[dict], *, question: str = "", sentence_ids: bool = False
) -> list[dict]:
    """Build evidence items fitting within quote/sentence-unit snippet and char budgets.

    Records are tried in rank order. When an oversized record must be shortened,
    a query-centered slice is tried before falling back to a prefix slice so
    answers located later in a passage are preserved.
    """
    q_terms = (
        {t for t in _search_terms(question)[0] if t not in _STOP and t not in _FRAMING_WORDS}
        if question
        else set()
    )
    enum_fn = sentence_unit_enums if sentence_ids else source_quote_enums
    snippet_cap = MAX_SENTENCE_UNITS if sentence_ids else MAX_SNIPPETS
    kept: list[dict] = []
    total_source_chars = 0
    total_snippets = 0
    total_quoted_chars = 0
    for record in records:
        for candidate in _candidate_records(record, q_terms):
            text_len = len(candidate.get("text", ""))
            if total_source_chars + text_len > MAX_SOURCE_CHARS:
                continue
            try:
                enums = enum_fn(evidence_items([candidate]))
            except (SourceBoundSchemaError, ValueError):
                continue
            snippets = next(iter(enums.values()), ())
            if not snippets:
                continue
            snip_count = len(snippets)
            snip_chars = sum(map(len, snippets))
            if (
                total_snippets + snip_count > snippet_cap
                or total_quoted_chars + snip_chars > MAX_QUOTED_CHARS
            ):
                continue
            total_source_chars += text_len
            total_snippets += snip_count
            total_quoted_chars += snip_chars
            kept.append(candidate)
            break
    return evidence_items(kept) if kept else []


async def ensure_canonical_cache(
    database: Database,
    runtime: RagRuntime,
    document: object,
    snapshot: GrantSnapshot,
    correlation_id: str,
    *,
    corpora_out: dict[str, list] | None = None,
    require_encoder: bool = True,
    deadline: float | None = None,
    cancelled: Event | None = None,
    on_fetch_start: Callable[[], None] | None = None,
) -> dict[UUID, list[dict]]:
    """Fetch canonical JSON from Document service for active grants lacking a local index.

    Returns a turn-local mapping of unindexed grant versions to parsed records so
    LRU evictions on ``runtime`` never drop an active grant before retrieval finishes.
    """
    if not snapshot.grants or (cancelled is not None and cancelled.is_set()):
        return {}
    turn_records: dict[UUID, list[dict]] = {}
    missing_ids: list[UUID] = []
    seen_all: set[UUID] = set()
    for grant in snapshot.grants:
        vid = grant.document_version_id
        if vid in seen_all:
            continue
        seen_all.add(vid)
        cached = runtime.canonical_records(vid, snapshot.canonical_sha256(vid))
        if cached:
            turn_records[vid] = cached
        else:
            missing_ids.append(vid)
    if not missing_ids or not hasattr(document, "canonical_artifact"):
        return turn_records

    pending_scope = snapshot.model_copy(
        update={
            "grants": tuple(
                grant for grant in snapshot.grants if grant.document_version_id not in turn_records
            )
        }
    )

    def find_indexed_versions() -> set[UUID]:
        hold = runtime.hold_models() if hasattr(runtime, "hold_models") else nullcontext()
        with hold:
            if (
                not require_encoder
                and corpora_out is None
                and active_corpora is _DEFAULT_ACTIVE_CORPORA
                and corpora_mod.active_corpora is _DEFAULT_ACTIVE_CORPORA
            ):
                return corpora_mod.published_compatible_version_ids(
                    database, runtime, pending_scope
                )
            active_fn = (
                active_corpora
                if active_corpora is not _DEFAULT_ACTIVE_CORPORA
                else corpora_mod.active_corpora
            )
            found = list(active_fn(database, runtime, pending_scope))
            if corpora_out is not None and len(pending_scope.grants) == len(snapshot.grants):
                corpora_out["items"] = found
            return {grant.document_version_id for grant, _ in found}

    executor = getattr(runtime, "executor", None)
    if executor is not None and callable(getattr(executor, "run", None)):
        indexed_versions = await executor.run(find_indexed_versions)
    else:
        indexed_versions = await run_in_threadpool(find_indexed_versions)
    pending_grants: list[ActiveGrant] = []
    seen_versions: set[UUID] = set()
    for grant in snapshot.grants:
        vid = grant.document_version_id
        if vid in indexed_versions or vid in seen_versions or vid in turn_records:
            continue
        seen_versions.add(vid)
        pending_grants.append(grant)
    if not pending_grants or (cancelled is not None and cancelled.is_set()):
        return turn_records

    if on_fetch_start is not None:
        on_fetch_start()

    sem = asyncio.Semaphore(4)

    async def fetch_and_parse(grant: ActiveGrant) -> None:
        if cancelled is not None and cancelled.is_set():
            return
        async with sem:
            if cancelled is not None and cancelled.is_set():
                return
            expected_sha256 = snapshot.canonical_sha256(grant.document_version_id)
            existing = runtime.canonical_records(grant.document_version_id, expected_sha256)
            if existing:
                turn_records[grant.document_version_id] = existing
                return
            artifact = await document.canonical_artifact(grant, correlation_id)
        if (cancelled is not None and cancelled.is_set()) or not isinstance(artifact, dict):
            return
        doc_name = (
            document.document_name(grant.document_version_id)
            if hasattr(document, "document_name")
            else None
        )
        records = await run_in_threadpool(
            parse_canonical_records, grant, artifact, document_name=doc_name
        )
        if records:
            turn_records[grant.document_version_id] = records
            # Filed under the digest this turn's grants reported; a newer artifact is
            # refetched on the next turn, whose grants report the new digest.
            runtime.store_canonical_records(
                grant.document_version_id,
                records,
                snapshot.canonical_sha256(grant.document_version_id),
            )

    fetch_all = asyncio.gather(*(fetch_and_parse(grant) for grant in pending_grants))
    if deadline is not None:
        fetch_budget = max(0.5, deadline - time.monotonic() - 2.0)
        try:
            await asyncio.wait_for(fetch_all, timeout=fetch_budget)
        except TimeoutError:
            logger.warning("canonical_cache_fetch_timeout")
    else:
        await fetch_all
    return turn_records


async def ensure_page_figures(
    runtime: RagRuntime,
    document: object,
    grants: GrantSnapshot | list[ActiveGrant] | tuple[ActiveGrant, ...],
    correlation_id: str,
    *,
    canonical_records: dict[UUID, list[dict]] | None = None,
    deadline: float | None = None,
    cancelled: Event | None = None,
) -> dict[UUID, dict[str, Any]]:
    """Resolve and cache reference-only figure maps for active grants (fail-open).

    Used by Quiz read paths so indexed corpora inherit page figure metadata
    without rebuilding Qdrant/S3 indexes or exposing raw image bytes.
    """
    snapshot = grants if isinstance(grants, GrantSnapshot) else None
    grant_list = list(grants.grants) if snapshot is not None else list(grants)
    resolved: dict[UUID, dict[str, Any]] = {}
    pending_grants: list[ActiveGrant] = []
    seen_versions: set[UUID] = set()

    for grant in grant_list:
        vid = grant.document_version_id
        if vid in seen_versions:
            continue
        seen_versions.add(vid)
        expected_sha256 = (
            snapshot.canonical_sha256(vid)
            if snapshot is not None
            else getattr(grant, "canonical_sha256", None)
        )
        if hasattr(runtime, "page_figures"):
            cached = runtime.page_figures(vid, expected_sha256)
            if cached is not None:
                resolved[vid] = cached
                continue
        cached_records = (canonical_records or {}).get(vid)
        if not cached_records and hasattr(runtime, "canonical_records"):
            cached_records = runtime.canonical_records(vid, expected_sha256)
        if cached_records:
            index = figure_index_from_records(cached_records)
            resolved[vid] = index
            if hasattr(runtime, "store_page_figures"):
                runtime.store_page_figures(vid, index, expected_sha256)
            continue
        pending_grants.append(grant)

    if (
        not pending_grants
        or not hasattr(document, "canonical_artifact")
        or (cancelled is not None and cancelled.is_set())
    ):
        return resolved

    sem = asyncio.Semaphore(4)

    async def fetch_one(grant: ActiveGrant) -> None:
        if cancelled is not None and cancelled.is_set():
            return
        vid = grant.document_version_id
        expected_sha256 = (
            snapshot.canonical_sha256(vid)
            if snapshot is not None
            else getattr(grant, "canonical_sha256", None)
        )
        try:
            async with sem:
                if cancelled is not None and cancelled.is_set():
                    return
                if hasattr(runtime, "page_figures"):
                    existing = runtime.page_figures(vid, expected_sha256)
                    if existing is not None:
                        resolved[vid] = existing
                        return
                artifact = await document.canonical_artifact(grant, correlation_id)
            if (cancelled is not None and cancelled.is_set()) or not isinstance(artifact, dict):
                return
            index = await run_in_threadpool(figure_index_from_artifact, grant, artifact)
            resolved[vid] = index
            if hasattr(runtime, "store_page_figures"):
                runtime.store_page_figures(vid, index, expected_sha256)
        except (httpx.HTTPError, AppError, TimeoutError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            logger.warning(
                "page_figures_fetch_failed version_id=%s error=%s",
                vid,
                type(exc).__name__,
            )

    fetch_all = asyncio.gather(*(fetch_one(grant) for grant in pending_grants))
    if deadline is not None:
        fetch_budget = max(0.5, deadline - time.monotonic() - 2.0)
        try:
            await asyncio.wait_for(fetch_all, timeout=fetch_budget)
        except TimeoutError:
            logger.warning("page_figures_fetch_timeout")
    else:
        await fetch_all
    return resolved
