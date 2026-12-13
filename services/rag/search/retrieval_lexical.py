"""Small exact lexical reference. Production inverted-index serving is separate."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
from itertools import pairwise
import math
import unicodedata

from .retrieval_plan import terms

_VI_TONES = frozenset("\u0300\u0301\u0303\u0309\u0323")
_VI_VOWELS = frozenset("aeiouy")
_VI_LEVEL_TONE_COMMON = frozenset({
    "hai", "ba", "cho", "bao", "khi", "sau", "ra", "qua", "ta", "xem",
    "trong", "theo", "nhau", "hay", "sao", "ai", "em", "anh", "con", "chia",
    "cao", "xa", "to", "xanh", "ngay", "ngang", "trang", "xong", "xin", "nghe",
})
# Explicit, collision-free Vietnamese i/y variants (lexical normalization only).
_IY_MAP = {
    "lí": "lý",
    "lĩ": "lỹ",
    "kí": "ký",
    "kì": "kỳ",
    "kỉ": "kỷ",
    "kĩ": "kỹ",
    "kị": "kỵ",
    "tỉ": "tỷ",
    "mĩ": "mỹ",
    "sĩ": "sỹ",
    "vĩ": "vỹ",
    "qui": "quy",
    "quí": "quý",
    "quì": "quỳ",
    "quỉ": "quỷ",
    "quĩ": "quỹ",
    "quị": "quỵ",
}
_FOLDED_IY_MAP = {
    "li": "ly",
    "ki": "ky",
    "ti": "ty",
    "mi": "my",
    "si": "sy",
    "vi": "vy",
    "qui": "quy",
}


@lru_cache(maxsize=8192)
def normalize_vi_orthography(token: str) -> str:
    """Canonicalize Vietnamese tone placement and explicit i/y variants for lexical search.

    Only operates on single alphabetic tokens so formulas/digits/multi-syllable foreign
    tokens stay untouched, and never alters source text or ``retrieval_plan.terms()``.
    """
    if not token or not token.isalpha():
        return token
    folded = unicodedata.normalize("NFC", token).casefold()
    nfd = unicodedata.normalize("NFD", folded)
    tones = [c for c in nfd if c in _VI_TONES]
    if len(tones) > 1:
        return folded
    if len(tones) == 1:
        base = [c for c in nfd if c not in _VI_TONES]
        units = []
        for ch in base:
            if unicodedata.category(ch) == "Mn" and units:
                units[-1] += ch
            else:
                units.append(ch)
        vowel_indices = [i for i, u in enumerate(units) if u[0] in _VI_VOWELS]
        if vowel_indices and vowel_indices[-1] - vowel_indices[0] + 1 == len(vowel_indices):
            last_v = vowel_indices[-1]
            units[last_v] = units[last_v] + tones[0]
            folded = unicodedata.normalize("NFC", "".join(units))
    return _IY_MAP.get(folded, folded)


def accent_fold(text):
    """Alternative search representation only; never a source-text correction."""
    value = unicodedata.normalize("NFD", text.casefold()).replace("đ", "d")
    return "".join(c for c in value if unicodedata.category(c) != "Mn")


def _accent_fallback_probe_tokens(text: str) -> tuple[list[str], bool]:
    alpha = [tok for tok in terms(text) if any(ch.isalpha() for ch in tok)]
    unaccented = [tok for tok in alpha if accent_fold(tok) == tok.casefold()]
    if not unaccented:
        return [], False
    if len(unaccented) == len(alpha):
        return unaccented, True
    suspect = [
        tok for tok in unaccented
        if len(tok) >= 3 and tok.casefold() not in _VI_LEVEL_TONE_COMMON
    ]
    return suspect, False


class FieldedBM25:
    """Compute statistics over the authorized subset, not denied document text."""
    def __init__(self, children, *, fold_accents=False, use_bigrams=True):
        if type(fold_accents) is not bool:
            raise ValueError("fold_accents must be bool")
        if type(use_bigrams) is not bool:
            raise ValueError("use_bigrams must be bool")
        self.children = children
        self.fold_accents = fold_accents
        self.fields = {}
        for name, getter in {
            "body": lambda c: c.get("index_body", c["text"]),
            "title": lambda c: c["section_path"][-1] if c["section_path"] else "",
            "path": lambda c: " > ".join(c.get("context_path", c["section_path"])),
        }.items():
            counts = [Counter(self.query_terms(getter(c))) for c in children]
            lengths = [sum(x.values()) for x in counts]
            average = sum(lengths) / max(1, len(lengths))
            postings = defaultdict(list)
            for i, row in enumerate(counts):
                for term, tf in row.items():
                    postings[term].append((i, tf))
            self.fields[name] = (lengths, average, postings)
        self.bigram_field = None
        if use_bigrams:
            bigram_counts = []
            for c in children:
                ordered = self.query_terms(c.get("index_body", c["text"]))
                bigram_counts.append(Counter(a + "\u241f" + b for a, b in zip(ordered, ordered[1:])))
            b_lengths = [sum(x.values()) for x in bigram_counts]
            b_average = sum(b_lengths) / max(1, len(b_lengths))
            b_postings = defaultdict(list)
            for i, row in enumerate(bigram_counts):
                for term, tf in row.items():
                    b_postings[term].append((i, tf))
            self.bigram_field = (b_lengths, b_average, b_postings)

    def query_terms(self, text):
        normalized = [normalize_vi_orthography(t) for t in terms(text)]
        if not self.fold_accents:
            return normalized
        return [
            _FOLDED_IY_MAP.get(folded, folded)
            for t in normalized
            if (folded := accent_fold(t))
        ]

    def matched_term_count(self, query):
        """Authorized-vocabulary coverage, not semantic answerability."""
        return sum(any(term in postings for _, _, postings in self.fields.values())
                   for term in set(self.query_terms(query)))

    def rank(self, query):
        ordered_terms = self.query_terms(query)
        query_terms = sorted(set(ordered_terms))
        contributions = defaultdict(list)
        for name, weight in (("body", 1.), ("title", .5), ("path", .25)):
            lengths, average, postings = self.fields[name]
            for term in query_terms:
                hits = postings.get(term, [])
                idf = math.log(1 + (len(self.children) - len(hits) + .5) / (len(hits) + .5))
                for i, tf in hits:
                    contributions[i].append(weight * idf * tf * 2.2 /
                        (tf + 1.2 * (.25 + .75 * lengths[i] / max(average, 1))))
        if self.bigram_field is not None and len(ordered_terms) > 1:
            lengths, average, postings = self.bigram_field
            q_bigrams = sorted({a + "\u241f" + b for a, b in pairwise(ordered_terms)})
            for term in q_bigrams:
                hits = postings.get(term, [])
                if not hits:
                    continue
                idf = math.log(1 + (len(self.children) - len(hits) + .5) / (len(hits) + .5))
                for i, tf in hits:
                    contributions[i].append(.25 * idf * tf * 2.2 /
                        (tf + 1.2 * (.25 + .75 * lengths[i] / max(average, 1))))
        scores = {i: math.fsum(values) for i, values in contributions.items()}
        ranked = sorted(scores, key=lambda i: (-scores[i], self.children[i]["id"]))
        return [(self.children[i]["id"], scores[i]) for i in ranked]


def global_bm25_rank_with_meta(
    bm25_entries: list[tuple[str, FieldedBM25]] | list[tuple[str, object, set[str]]],
    query: str,
    *,
    fold_accents: bool | None = None,
    limit: int | None = 24,
) -> tuple[list[tuple[str, str, float]], dict]:
    """Score across multiple separate corpora and return ``(results, meta)``."""
    meta = {"fold_accents_used": False}
    if not bm25_entries or not isinstance(query, str) or not query.strip():
        return [], meta

    def _build_indexes(use_folded: bool) -> list[tuple[str, FieldedBM25]]:
        out: list[tuple[str, FieldedBM25]] = []
        for entry in bm25_entries:
            if len(entry) == 2:
                sid, bm25 = entry
                if not isinstance(bm25, FieldedBM25):
                    raise TypeError("Expected (source_id, FieldedBM25)")
                if bm25.fold_accents == use_folded:
                    out.append((sid, bm25))
                else:
                    out.append((sid, FieldedBM25(bm25.children, fold_accents=use_folded)))
            else:
                sid, retriever, allowed_ids = entry
                raw_eligible = {
                    cid
                    for cid in allowed_ids
                    if cid in retriever.children and retriever.children[cid].get("retrieval_eligible")
                }
                if not raw_eligible:
                    continue
                if hasattr(retriever, "parents"):
                    from ..chunking.chunk_views import eligible_with_context

                    context_only = {
                        cid
                        for cid in allowed_ids
                        if cid in retriever.children and retriever.children[cid].get("context_eligible")
                    }
                    packing_allowed = eligible_with_context(
                        retriever.children, retriever.parents, raw_eligible | context_only
                    )
                    eligible = frozenset(raw_eligible & packing_allowed)
                else:
                    eligible = frozenset(raw_eligible)
                if not eligible:
                    continue
                out.append((sid, retriever._lexical_index(eligible, use_folded)))
        return out

    def _global_unique_hits(active_indexes: list[tuple[str, FieldedBM25]], probe_terms: list[str]) -> int:
        if not active_indexes or not probe_terms:
            return 0
        q_terms = active_indexes[0][1].query_terms(" ".join(probe_terms))
        matched = 0
        for term in set(q_terms):
            if any(
                term in postings
                for _, bm in active_indexes
                for _, _, postings in bm.fields.values()
            ):
                matched += 1
        return matched

    if fold_accents is None:
        orig_indexes = _build_indexes(False)
        if not orig_indexes:
            return [], meta
        probe_terms, all_unaccented = _accent_fallback_probe_tokens(query)
        if probe_terms:
            orig_hits = _global_unique_hits(orig_indexes, probe_terms)
            folded_indexes = _build_indexes(True)
            folded_hits = _global_unique_hits(folded_indexes, probe_terms)
            use_folded = (
                folded_hits > orig_hits
                if all_unaccented
                else (
                    folded_hits - orig_hits >= 2
                    or (folded_hits > orig_hits and orig_hits == 0 and len(probe_terms) >= 2)
                )
            )
            meta["fold_accents_used"] = bool(use_folded)
            indexes = folded_indexes if use_folded else orig_indexes
        else:
            indexes = orig_indexes
    else:
        meta["fold_accents_used"] = bool(fold_accents)
        indexes = _build_indexes(bool(fold_accents))

    if not indexes:
        return [], meta
    total_docs = sum(len(bm.children) for _, bm in indexes)
    if total_docs == 0:
        return [], meta

    ordered_terms = indexes[0][1].query_terms(query)
    query_terms = sorted(set(ordered_terms))
    contributions: dict[tuple[str, str], list[float]] = defaultdict(list)

    for name, weight in (("body", 1.0), ("title", 0.5), ("path", 0.25)):
        total_len = sum(sum(bm.fields[name][0]) for _, bm in indexes)
        global_avg = total_len / max(1, total_docs)
        for term in query_terms:
            global_df = sum(len(bm.fields[name][2].get(term, ())) for _, bm in indexes)
            if not global_df:
                continue
            idf = math.log(1 + (total_docs - global_df + 0.5) / (global_df + 0.5))
            for sid, bm in indexes:
                lengths, _, postings = bm.fields[name]
                for local_idx, tf in postings.get(term, ()):
                    cid = bm.children[local_idx]["id"]
                    contributions[(sid, cid)].append(
                        weight
                        * idf
                        * tf
                        * 2.2
                        / (tf + 1.2 * (0.25 + 0.75 * lengths[local_idx] / max(global_avg, 1)))
                    )

    if all(bm.bigram_field is not None for _, bm in indexes) and len(ordered_terms) > 1:
        b_total_len = sum(sum(bm.bigram_field[0]) for _, bm in indexes if bm.bigram_field is not None)
        b_avg = b_total_len / max(1, total_docs)
        q_bigrams = sorted({a + "\u241f" + b for a, b in pairwise(ordered_terms)})
        for term in q_bigrams:
            global_df = sum(
                len(bm.bigram_field[2].get(term, ()))
                for _, bm in indexes
                if bm.bigram_field is not None
            )
            if not global_df:
                continue
            idf = math.log(1 + (total_docs - global_df + 0.5) / (global_df + 0.5))
            for sid, bm in indexes:
                assert bm.bigram_field is not None
                b_lengths, _, b_postings = bm.bigram_field
                for local_idx, tf in b_postings.get(term, ()):
                    cid = bm.children[local_idx]["id"]
                    contributions[(sid, cid)].append(
                        0.25
                        * idf
                        * tf
                        * 2.2
                        / (tf + 1.2 * (0.25 + 0.75 * b_lengths[local_idx] / max(b_avg, 1)))
                    )

    scores = {key: math.fsum(values) for key, values in contributions.items()}
    ranked = sorted(scores, key=lambda key: (-scores[key], key[0], key[1]))
    results = [(sid, cid, scores[(sid, cid)]) for sid, cid in ranked]
    return (results[:limit] if limit is not None else results), meta


def global_bm25_rank(
    bm25_entries: list[tuple[str, FieldedBM25]] | list[tuple[str, object, set[str]]],
    query: str,
    *,
    fold_accents: bool | None = None,
    limit: int | None = 24,
) -> list[tuple[str, str, float]]:
    """Score across multiple separate corpora using aggregated global N, df, and avgdl.

    Accepts either ``[(source_id, FieldedBM25), ...]`` directly or
    ``[(source_id, TextRetriever, allowed_child_ids), ...]`` and produces the
    same BM25 scores as one unified index without merging corpus storage.
    """
    results, _ = global_bm25_rank_with_meta(
        bm25_entries,
        query,
        fold_accents=fold_accents,
        limit=limit,
    )
    return results
