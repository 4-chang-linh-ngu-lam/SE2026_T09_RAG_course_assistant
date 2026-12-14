"""Vietnamese grade 6-12 multi-hop query guards, deterministic splitting, and branch interleaving."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence

from ..search.retrieval_lexical import accent_fold

MAX_SUB_QUERIES = 3
MAX_FOLLOWUP_QUERIES = 2

_ANCHOR_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "for", "from", "with", "that", "this", "these", "those",
    "what", "who", "where", "when", "which", "why", "how", "is", "are", "was", "were",
    "does", "did", "do", "has", "have", "had", "not", "same", "both", "between", "compare",
    "difference", "differences", "than", "vs", "versus",
    "va", "voi", "hay", "hoac", "cua", "la", "co", "cac", "nhung", "mot", "ve", "o", "tai",
    "cho", "nao", "gi", "ai", "dau", "khi", "sao", "thi", "ma", "de", "tu", "den",
    "duoc", "trong", "ngoai", "tren", "duoi", "nay", "day", "kia", "ay", "nhu",
    "bao", "nhieu", "neu", "giai", "thich", "biet", "tom", "tat", "em", "minh",
    "toi", "to", "ban", "cau", "thay", "sgk", "lieu", "sach", "giao", "khoa",
    "so", "sanh", "phan", "giua", "khac", "nhau", "giong", "diem", "su", "mat", "net",
    "tao", "ra", "lam", "xem", "hoi", "con", "vay", "chua", "khong",
})

_STRUCTURAL_NUM_SPAN_RE = re.compile(
    r"\b(?:chuong|chapter|phan|chu\s+de|unit|muc|bai(?:\s+tap)?|vi\s+du|trang|page|tr|"
    r"cau(?:\s+hoi)?|hinh|bang|nhom|lop|o\s+so|chu\s+k[iy]|tiet)\s+\d+(?:\.\d+)*\s*[a-e]?\b",
    re.IGNORECASE,
)
_ATOMIC_Z_RE = re.compile(r"\bz\s*=\s*\d+\b", re.IGNORECASE)
_CHEM_PROPERTY_CUE_RE = re.compile(
    r"\b(?:tac\s+dung|phan\s+ung|tao\s+ra|tinh\s+chat|nguyen\s+to|kim\s+loai|phi\s+kim|"
    r"khi\s+hiem|la\s+gi|oxit|oxide|hidroxit|hydroxide|cau\s+hinh|chu\s+k[iy]|nhom)\b",
    re.IGNORECASE,
)
_CONCRETE_EXPR_RE = re.compile(
    r"(?:=|y''?|f''?\(|\\(?:frac|int|sqrt|sum|lim)\b|->|→|\$[^$]+\$|"
    r"\b\d+[xyztrλ]\b|\b[xyztrλ]\^\d|\b[xyztr]\d*\s*[+\-*/^])",
    re.IGNORECASE,
)
_STEM_QUANTITY_RE = re.compile(
    r"(?:\b\d+(?:[.,]\d+)?\s*(?:km/h|m/s|mol|gam|g|kg|lit|ml|cm|mm|dm|km|m|s|h|phut|gio|"
    r"v|a|w|j|n|pa|ohm|ω)\b|\b\d+(?:[.,]\d+)?\s*%)",
    re.IGNORECASE,
)
_EXERCISE_FRAMING_RE = re.compile(
    r"\b(?:giai\s+(?:giup|ho|cho\s+(?:minh|em|toi|to|ban)\s+)?(?:bai|phuong\s+trinh|"
    r"he\s+phuong\s+trinh|bat\s+phuong\s+trinh)|"
    r"tim\s+(?:x|y|z|m|k|nghiem)\b|chung\s+minh\b|"
    r"cho\s+(?:tam\s+giac|hinh|phuong\s+trinh|he\s+phuong\s+trinh|bieu\s+thuc|duong\s+tron|ham\s+so)\b|"
    r"can\s+bang\s+(?:lai\s+)?phuong\s+trinh|viet\s+phuong\s+trinh\s+(?:phan\s+ung|hoa\s+hoc)|"
    r"rut\s+gon\s+bieu\s+thuc|bai\s+tap\s+\d|vi\s+du\s+\d)\b",
    re.IGNORECASE,
)
_CONCEPTUAL_OR_COMPARE_RE = re.compile(
    r"\b(?:so\s+sanh|phan\s+biet|khac\s+nhau|khac\s+biet|giong\s+nhau|khac\s+gi|"
    r"cach\s+(?:giai|tinh|tim|xac\s+dinh|can\s+bang)|phuong\s+phap\s+giai|quy\s+trinh\s+giai|"
    r"khai\s+niem|dinh\s+nghia|y\s+nghia|nhuoc\s+diem|uu\s+diem|compare|difference\s+between)\b",
    re.IGNORECASE,
)

_COMPARE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:hay|em\s+hay|ban\s+hay|neu|hay\s+neu|cho\s+biet|giai\s+thich)\s+)*"
    r"(?:(?:so\s+sanh|phan\s+biet)\s+)?"
    r"(?:(?:nhung|cac)\s+)?(?:(?:diem|su|net)\s+)?"
    r"(?:(?:giong\s+(?:va|voi)\s+khac\s+nhau|khac\s+nhau|khac\s+biet|giong\s+nhau)\s+giua|"
    r"(?:so\s+sanh|phan\s+biet)(?:\s+giua)?|compare|differences?\s+between)\s+",
    re.IGNORECASE,
)
_COMPARE_SUFFIX_RE = re.compile(
    r"(?:\s*(?:\b(?:la\s+gi|nhu\s+the\s+nao|nhu\s+nao|the\s+nao|ra\s+sao|"
    r"o\s+diem\s+nao|ve\s+mat\s+nao|khac\s+nhau\s+nhu\s+the\s+nao)\b|[?？!。;,]))+\s*$",
    re.IGNORECASE,
)
_COMPARE_SPLIT_RE = re.compile(r"\s+\b(?:va|voi|vs\.?|versus|and)\b\s+", re.IGNORECASE)
_ALT_COMPARE_RE = re.compile(
    r"^\s*(.+?)\s+\bkhac\s+gi\s+(?:so\s+voi|voi)\s+(.+?)\s*$",
    re.IGNORECASE,
)

_ANAPHORIC_CLAUSE_START_RE = re.compile(
    r"^\s*(?:(?:the|vay)\s+con\s+|con\s+)?"
    r"(?:no|chung|ho|chat\s+do|kim\s+loai\s+do|nguyen\s+to\s+do|cai\s+do|dieu\s+do|"
    r"ong\s+ay|ba\s+ay|anh\s+ay|chi\s+ay|co\s+ay|tac\s+gia\s+do|dinh\s+luat\s+do|"
    r"hien\s+tuong\s+do|qua\s+trinh\s+do|co\s+quan\s+do|bao\s+quan\s+do|it|they)\b",
    re.IGNORECASE,
)

_BRIDGE_PERIODIC_RE = re.compile(
    r"\b(?:nguyen\s+to|kim\s+loai|phi\s+kim|khi\s+hiem|chat)\b.{0,90}"
    r"\b(?:o\s+(?:so\s+)?\d+|so\s+hieu\s+nguyen\s+tu|z\s*=\s*\d+|chu\s+k[iy]\s*\d+|"
    r"nhom\s+[ivx]+a?|cau\s+hinh\s+electron)\b.{0,120}"
    r"\b(?:tac\s+dung|phan\s+ung|tao\s+ra|tinh\s+chat|oxit|oxide|hidroxit|hydroxide|"
    r"cong\s+thuc|hoa\s+tri|lien\s+ket|dieu\s+che|ung\s+dung|mau|quy\s+tim|la\s+chat\s+gi)\b",
    re.IGNORECASE,
)
_BRIDGE_PRODUCT_RE = re.compile(
    r"\b(?:san\s+pham|chat\s+(?:ran|khi|ket\s+tua|tao\s+thanh|thu\s+duoc)|"
    r"khi\s+(?:sinh\s+ra|thu\s+duoc|thoat\s+ra)|dung\s+dich\s+thu\s+duoc)\b.{0,100}"
    r"\b(?:khi|cua\s+phan\s+ung|tu)\b.{0,100}"
    r"\b(?:tac\s+dung|phan\s+ung|lam\s+quy|co\s+mau|co\s+tinh\s+chat|"
    r"tan\s+trong|nhan\s+biet|la\s+gi|tao\s+ra)\b",
    re.IGNORECASE,
)
_BRIDGE_ENTITY_CHAIN_RE = re.compile(
    r"\b(?:tac\s+gia|nha\s+(?:van|tho|khoa\s+hoc|vat\s+l[iy]|hoa\s+hoc|sinh\s+hoc|toan\s+hoc)|"
    r"nguoi\s+(?:phat\s+minh|sang\s+che|tim\s+ra|de\s+xuat|viet)|"
    r"bao\s+quan|co\s+quan|te\s+bao|dinh\s+luat|hien\s+tuong)\b.{0,90}"
    r"\b(?:cua|viet|sang\s+tac|phat\s+minh|tim\s+ra|dam\s+nhiem|thuc\s+hien|giai\s+thich|mang\s+ten)\b.{0,100}"
    r"\b(?:sinh\s+nam|mat\s+nam|nuoc\s+nao|que\s+o\s+dau|tac\s+pham|co\s+cau\s+tao|"
    r"gom\s+nhung|hoat\s+dong|la\s+ai|la\s+gi|ten\s+gi|duoc\s+dung|dung\s+de)\b",
    re.IGNORECASE,
)
_BRIDGE_SAME_TURN_CHAIN_RE = re.compile(
    r"[?？]\s*(?:(?:the|vay)\s+con\s+|con\s+)?"
    r"(?:no|chung|chat\s+do|kim\s+loai\s+do|nguyen\s+to\s+do|ong\s+ay|ba\s+ay|"
    r"tac\s+gia\s+do|dinh\s+luat\s+do|hien\s+tuong\s+do|qua\s+trinh\s+do|"
    r"co\s+quan\s+do|bao\s+quan\s+do)\b",
    re.IGNORECASE,
)

_INTERROGATIVE_CUE_RE = re.compile(
    r"\b(?:gi|nao|ai|o\s+dau|khi\s+nao|bao\s+nhieu|tai\s+sao|vi\s+sao|"
    r"nhu\s+the\s+nao|nhu\s+nao|the\s+nao|ra\s+sao|la\s+gi|"
    r"what|who|where|when|why|how|which)\b",
    re.IGNORECASE,
)
_COMPOUND_JOIN_SPLIT_RE = re.compile(
    r"\s*[,;]\s*|\s+\b(?:va|cung|dong\s+thoi|and|also)\b\s*",
    re.IGNORECASE,
)
_CHEM_FORMULA_RE = re.compile(r"\b(?:[A-Z][a-z]?\d*){1,6}\b")
_DUPLICATE_ADJACENT_RE = re.compile(r"\b([^\W_]+)(?:\s+\1\b)+", re.IGNORECASE | re.UNICODE)


def _fold_preserving_spans(text: str) -> tuple[str, list[int]]:
    """Fold diacritics while preserving 1-based character index mapping back to NFC original."""
    nfc = unicodedata.normalize("NFC", text)
    folded_chars: list[str] = []
    idx_map: list[int] = []
    for idx, ch in enumerate(nfc):
        folded = accent_fold(ch)
        if not folded:
            continue
        for fc in folded:
            folded_chars.append(fc)
            idx_map.append(idx)
    idx_map.append(len(nfc))
    return "".join(folded_chars), idx_map


def clean_sub_query(query: str, *, max_chars: int = 200) -> str:
    """Normalize bullet noise and adjacent repeated words without rewriting STEM notation."""
    if not isinstance(query, str):
        return ""
    value = " ".join(query.strip().split())
    value = value.lstrip("•-* \t.:;").strip()
    if not value:
        return ""
    value = _DUPLICATE_ADJACENT_RE.sub(r"\1", value).strip()
    if len(value) > max_chars:
        cut = value.rfind(" ", 0, max_chars)
        value = value[:cut].rstrip() if cut > max_chars // 2 else value[:max_chars].rstrip()
    return value


def query_anchor_terms(text: str) -> set[str]:
    """Extract normalized lexical anchors, chemical symbols/formulas, and numbers."""
    if not isinstance(text, str) or not text.strip():
        return set()
    folded = accent_fold(text)
    terms_set = {
        tok
        for tok in re.findall(r"\w+", folded, flags=re.UNICODE)
        if len(tok) >= 3 and tok not in _ANCHOR_STOPWORDS
    }
    for match in re.findall(r"\b(?:[A-Z][a-z]?\d*){1,6}\b", text):
        low = match.casefold()
        if len(low) >= 2 or low in {"h", "c", "n", "o", "p", "s", "k", "f", "i", "u", "r", "z"}:
            terms_set.add(low)
    terms_set.update(re.findall(r"\b\d+\b", text))
    return terms_set


def is_usable_sub_query(query: str, anchors: Iterable[str]) -> bool:
    """Verify a sub-query shares grounded anchors and is not an isolated fragment."""
    cleaned = clean_sub_query(query)
    if not cleaned:
        return False
    q_terms = query_anchor_terms(cleaned)
    if not q_terms:
        return False
    if not any(
        q_terms & query_anchor_terms(anchor)
        for anchor in anchors
        if isinstance(anchor, str) and anchor.strip()
    ):
        return False
    if len(q_terms) >= 2:
        return True
    folded = accent_fold(cleaned)
    return bool(
        _INTERROGATIVE_CUE_RE.search(folded)
        or "?" in cleaned
        or "？" in cleaned
        or _CHEM_FORMULA_RE.search(cleaned)
        or _STRUCTURAL_NUM_SPAN_RE.search(folded)
    )


def is_exercise_query(query: str) -> bool:
    """Return True when ``query`` is a single concrete problem that must not be split."""
    if not isinstance(query, str) or not query.strip():
        return False
    folded = accent_fold(query)
    expr_target = folded
    if _ATOMIC_Z_RE.search(folded) and _CHEM_PROPERTY_CUE_RE.search(folded):
        expr_target = _ATOMIC_Z_RE.sub(" ", folded)
    if _CONCRETE_EXPR_RE.search(expr_target):
        return True
    unit_target = _STRUCTURAL_NUM_SPAN_RE.sub(" ", folded)
    if _STEM_QUANTITY_RE.search(unit_target):
        return True
    return bool(
        _EXERCISE_FRAMING_RE.search(folded) and not _CONCEPTUAL_OR_COMPARE_RE.search(folded)
    )


def _trim_compare_side(text: str) -> str:
    cleaned = clean_sub_query(text).strip("?？!。;, ")
    return cleaned


def deterministic_sub_queries(query: str, *, max_queries: int = MAX_SUB_QUERIES) -> tuple[str, ...]:
    """Deterministically split unambiguous comparison or multi-question turns (0 LLM)."""
    if not isinstance(query, str) or not query.strip() or is_exercise_query(query):
        return ()

    nfc = unicodedata.normalize("NFC", query)
    folded, idx_map = _fold_preserving_spans(nfc)

    prefix_match = _COMPARE_PREFIX_RE.match(folded)
    if prefix_match is not None:
        rest_start = idx_map[prefix_match.end()]
        rest_orig = nfc[rest_start:]
        rest_folded, rest_map = _fold_preserving_spans(rest_orig)
        suffix_match = _COMPARE_SUFFIX_RE.search(rest_folded)
        if suffix_match is not None:
            core_orig = rest_orig[: rest_map[suffix_match.start()]]
            core_folded = rest_folded[: suffix_match.start()]
        else:
            core_orig = rest_orig
            core_folded = rest_folded

        split_matches = list(_COMPARE_SPLIT_RE.finditer(core_folded))
        if split_matches:
            parts: list[str] = []
            cursor = 0
            for m in split_matches:
                part_orig = _trim_compare_side(core_orig[cursor : rest_map[m.start()]])
                cursor = rest_map[m.end()]
                if part_orig:
                    parts.append(part_orig)
            tail_orig = _trim_compare_side(core_orig[cursor:])
            if tail_orig:
                parts.append(tail_orig)
            if 2 <= len(parts) <= max_queries:
                unique_parts: list[str] = []
                seen_cf: set[str] = set()
                for part in parts:
                    cf = part.casefold()
                    if cf not in seen_cf and query_anchor_terms(part):
                        seen_cf.add(cf)
                        unique_parts.append(part)
                if len(unique_parts) >= 2:
                    return tuple(unique_parts)

    alt_match = _ALT_COMPARE_RE.match(folded)
    if alt_match is not None:
        left_orig = _trim_compare_side(nfc[idx_map[alt_match.start(1)] : idx_map[alt_match.end(1)]])
        right_orig = _trim_compare_side(nfc[idx_map[alt_match.start(2)] : idx_map[alt_match.end(2)]])
        if (
            left_orig
            and right_orig
            and left_orig.casefold() != right_orig.casefold()
            and query_anchor_terms(left_orig)
            and query_anchor_terms(right_orig)
        ):
            return (left_orig, right_orig)[:max_queries]

    raw_q_parts = re.split(r"[?？]+", nfc)
    q_parts = [clean_sub_query(part) for part in raw_q_parts if part and part.strip()]
    if 2 <= len(q_parts) <= max_queries:
        if any(
            _ANAPHORIC_CLAUSE_START_RE.match(accent_fold(part))
            for part in q_parts[1:]
        ):
            return ()
        if all(len(query_anchor_terms(part)) >= 2 or len(part.split()) >= 3 for part in q_parts):
            deduped: list[str] = []
            seen_q: set[str] = set()
            for part in q_parts:
                cf = part.casefold()
                if cf not in seen_q:
                    seen_q.add(cf)
                    deduped.append(part)
            if len(deduped) >= 2:
                return tuple(deduped)
    return ()


def needs_bridge_check(query: str) -> bool:
    """Detect grade 6-12 indirect-entity two-tier questions needing evidence follow-up."""
    if not isinstance(query, str) or not query.strip() or is_exercise_query(query):
        return False
    folded = accent_fold(query)
    return bool(
        _BRIDGE_PERIODIC_RE.search(folded)
        or _BRIDGE_PRODUCT_RE.search(folded)
        or _BRIDGE_ENTITY_CHAIN_RE.search(folded)
        or _BRIDGE_SAME_TURN_CHAIN_RE.search(folded)
    )


_VN_DIACRITIC_RE = re.compile(r"[\u00C0-\u024F\u1E00-\u1EFF]")
_VN_STRONG_SHORTHAND_RE = re.compile(
    r"\b(?:ntn|ko|dc|dk|bpt|hpt|gtln|gtnn)\b",
    re.IGNORECASE,
)
_UNACCENTED_VN_CUE_RE = re.compile(
    r"\b(?:pt|k|giai\s+thich|la\s+gi|nhu\s+the\s+nao|tai\s+sao|vi\s+sao|"
    r"phuong\s+trinh|vi\s+phan|tuyen\s+tinh|ham\s+so|tich\s+phan|dao\s+ham|"
    r"khong|duoc|cua|trong|so\s+sanh|phan\s+biet|dinh\s+nghia|dinh\s+ly|"
    r"tinh\s+chat|nguyen\s+ham|luong\s+giac|hinh\s+hoc|vat\s+li|hoa\s+hoc|sinh\s+hoc)\b",
    re.IGNORECASE,
)


def needs_query_normalization(query: str) -> bool:
    """Detect noisy unaccented/teencode Vietnamese queries needing normalization."""
    if not isinstance(query, str) or not query.strip() or is_exercise_query(query):
        return False
    stripped = " ".join(query.strip().split())
    if len(stripped.split()) < 3:
        return False
    if _VN_DIACRITIC_RE.search(stripped):
        return False
    if _VN_STRONG_SHORTHAND_RE.search(stripped):
        return True
    return len(_UNACCENTED_VN_CUE_RE.findall(stripped)) >= 2


def needs_llm_decompose(query: str) -> bool:
    """True only when a non-exercise turn contains 2+ interrogative clauses not caught by rules."""
    if not isinstance(query, str) or not query.strip() or is_exercise_query(query):
        return False
    if len(deterministic_sub_queries(query)) >= 2:
        return False
    folded = accent_fold(query)
    clauses = [c.strip() for c in _COMPOUND_JOIN_SPLIT_RE.split(folded) if c and c.strip()]
    if len(clauses) < 2:
        return False
    cue_count = sum(1 for clause in clauses if _INTERROGATIVE_CUE_RE.search(clause))
    return cue_count >= 2


def check_branch_coverage(
    sub_queries: Sequence[str],
    branch_records: Sequence[Sequence[dict]],
    *,
    min_overlap: float = 0.25,
) -> list[str]:
    """Return up to MAX_FOLLOWUP_QUERIES sub-queries lacking clear round-1 evidence support."""
    uncovered: list[str] = []
    for idx, sq in enumerate(sub_queries):
        records = branch_records[idx] if idx < len(branch_records) else ()
        if not records:
            uncovered.append(sq)
        else:
            sq_terms = query_anchor_terms(sq)
            if sq_terms:
                best_overlap = 0.0
                best_dense = 0.0
                for rec in records[:3]:
                    if not isinstance(rec, Mapping):
                        continue
                    rec_terms = query_anchor_terms(str(rec.get("text", "")))
                    overlap = len(sq_terms & rec_terms) / len(sq_terms)
                    best_overlap = max(best_overlap, overlap)
                    dscore = rec.get("_dense_score")
                    if (
                        isinstance(dscore, (int, float))
                        and not isinstance(dscore, bool)
                        and float(dscore) > best_dense
                    ):
                        best_dense = float(dscore)
                if best_overlap < min_overlap and best_dense < 0.55:
                    uncovered.append(sq)
        if len(uncovered) >= MAX_FOLLOWUP_QUERIES:
            break
    return uncovered


def interleave_multi_query_records(
    query_batches: Sequence[Sequence[dict]],
    *,
    per_source: int = 6,
    limit: int = 10,
    overlaps_fn: Callable[[dict, dict], bool] | None = None,
) -> list[dict]:
    """Interleave rank-0, rank-1, ... records across query branches with source quotas."""
    non_empty = [list(batch) for batch in query_batches if batch]
    if not non_empty or limit <= 0 or per_source <= 0:
        return []
    kept: list[dict] = []
    per: Counter[str] = Counter()
    seen_ids: set[tuple[str, str]] = set()
    seen_payloads: set[str] = set()
    max_rank = max(len(batch) for batch in non_empty)
    for rank in range(max_rank):
        for batch in non_empty:
            if rank >= len(batch):
                continue
            rec = batch[rank]
            if not isinstance(rec, Mapping):
                continue
            rec_dict = dict(rec)
            sid = str(rec_dict.get("source_id") or "")
            if per[sid] >= per_source:
                continue
            cid = rec_dict.get("id")
            if isinstance(cid, str) and cid:
                id_key = (sid, cid)
                if id_key in seen_ids:
                    continue
            else:
                id_key = None
            payload = " ".join(str(rec_dict.get("text", "")).split())
            if payload and payload in seen_payloads:
                continue
            if overlaps_fn is not None and any(overlaps_fn(rec_dict, other) for other in kept):
                continue
            if id_key is not None:
                seen_ids.add(id_key)
            if payload:
                seen_payloads.add(payload)
            kept.append(rec_dict)
            per[sid] += 1
            if len(kept) >= limit:
                return kept
    return kept
