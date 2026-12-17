"""Version-bound, authorization-scoped offline retrieval for educational text.

Owns no service DB, source grants or ingestion pipeline. Exact search is a small
corpus reference, not an ANN/HTTP server. Authorization is a REQUIRED fresh caller
callback, checked before retrieval and again before returning any source payload.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import threading
import time
import weakref
from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass
from functools import _CacheInfo
from pathlib import Path

from ..chunking.chunk_views import eligible_with_context
from ..chunking.chunking import validate_chunking
from ..chunking.token_budget import memoize_counter
from ..embedding.contracts import (
    canary_vectors_compatible,
    compute_canary_vectors,
    encoder_identities_compatible,
)
from ..indexing.embedding_store import (
    compatibility_profile_id,
    load_generation,
    profile_id,
)
from ..indexing.rag_corpus import input_counter
from ..packing.passage_context import passage_context
from ..packing.retrieval_context import expand_context
from ..search.retrieval_bridge import bridge_rankings
from ..search.retrieval_diversity import mmr_ids
from ..search.retrieval_fusion import fuse_rankings
from ..search.retrieval_lexical import (
    FieldedBM25,
    _accent_fallback_probe_tokens,
    normalize_vi_orthography,
)
from ..search.retrieval_plan import (
    _PAGE_ANCHOR_LABELS,
    SearchRequest,
    anchors,
    exercise_anchors,
    exercise_query_anchors,
    explicit_exercise_query_anchors,
    facet_supported,
    make_plan,
    topic_terms,
)
from ..search.retrieval_probes import augment_fused, probe_candidates
from ..search.text_reranking import PairBudgetError

RETRIEVAL_VERSION = "idp-text-retrieval-2"
_QUERY_VECTOR_CACHE_LOCK = threading.Lock()
_SOLVE_BAI_RE = re.compile(
    r"\b(?:giải|làm|chữa|hướng\s+dẫn(?:\s+giải)?|đáp\s+án|lời\s+giải)\s+bài\s+\d",
    re.IGNORECASE,
)
_LESSON_CUE_RE = re.compile(
    r"\b(?:lý\s+thuyết|li\s+thuyet|tóm\s+tắt|tom\s+tat|khái\s+niệm|khai\s+niem|"
    r"định\s+nghĩa|dinh\s+nghia|nội\s+dung|noi\s+dung|kiến\s+thức|kien\s+thuc|"
    r"ghi\s+nhớ|ghi\s+nho)\b",
    re.IGNORECASE,
)


class _LexicalIndexCache:
    """Bounded LRU lexical index cache using a weak owner reference (no ref cycle)."""

    def __init__(self, owner: TextRetriever, *, maxsize: int = 4) -> None:
        self._owner = weakref.ref(owner)
        self._maxsize = maxsize
        self._cache: OrderedDict[tuple[frozenset[str], bool], FieldedBM25] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def __call__(self, eligible, fold_accents) -> FieldedBM25:
        owner = self._owner()
        if owner is None:
            raise RuntimeError("TextRetriever has been collected")
        key = (frozenset(eligible), bool(fold_accents))
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._hits += 1
                self._cache.move_to_end(key)
                return cached
        built = owner._build_lexical_index(key[0], key[1])
        with self._lock:
            existing = self._cache.get(key)
            if existing is not None:
                self._hits += 1
                self._cache.move_to_end(key)
                return existing
            self._misses += 1
            self._cache[key] = built
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)
            return built

    def cache_info(self) -> _CacheInfo:
        with self._lock:
            return _CacheInfo(self._hits, self._misses, self._maxsize, len(self._cache))

    def cache_clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._hits = 0
            self._misses = 0


class AccessChangedError(PermissionError):
    """Discard this result; the caller must retry with fresh current grants."""


@dataclass(frozen=True)
class RetrievalConfig:
    arms: tuple[str, ...] = ("dense", "lexical", "structure", "section")
    recall_per_arm: int = 20
    fusion_limit: int = 40
    rerank_limit: int = 20
    seed_limit: int = 8
    context_tokens: int = 2048
    rrf_constant: int = 60
    neighbor_radius: int = 1
    linked_unit_limit: int = 4
    decompose_comparisons: bool = True
    balance_facets: bool = True
    enable_recovery: bool = True
    soft_deadline_ms: int = 10000
    seed_selection: str = "ranked"
    mmr_weight: float = .7
    accent_fallback: bool = True
    fusion_method: str = "rrf"
    lexical_fusion_weight: float = 1.0
    section_fusion_weight: float = 0.02
    lexical_probe_limit: int = 0
    lexical_probe_hits: int = 2
    probe_seed_limit: int = 0
    context_selection: str = "chunks"
    passage_pool: str = "seeds"
    passage_window: int = 0
    passage_bigrams: bool = False
    context_expansion: str = "neighbors"
    compact_seed_reservation: bool = False
    extend_continuations: bool = False
    passage_strategy: str = "bm25"
    passage_gate: str = "always"
    # Lexical bridge hop (search/retrieval_bridge.py); 0 keeps it off.
    bridge_seeds: int = 0
    # Experimental Layer B: opt-in additive boost from accent-folded BM25 for accented queries; 0 keeps it off.
    lexical_folded_boost: float = 0.0

    def __post_init__(self):
        if type(self.passage_window) is not int or not 0 <= self.passage_window <= 2:
            raise ValueError("invalid passage window")
        if type(self.passage_bigrams) is not bool:
            raise ValueError("passage_bigrams must be bool")
        if not isinstance(self.context_selection, str) or self.context_selection not in {"chunks", "passages"}:
            raise ValueError("invalid context selection")
        if not isinstance(self.passage_pool, str) or self.passage_pool not in {"seeds", "fused"}:
            raise ValueError("invalid passage pool")
        if not isinstance(self.passage_strategy, str) or self.passage_strategy not in {
                "bm25", "rank_lexical", "rank_lexical_density", "cross_encoder", "sentence_lexical"}:
            raise ValueError("invalid passage strategy")
        if not isinstance(self.passage_gate, str) or self.passage_gate not in {"always", "accent_fallback"}:
            raise ValueError("invalid passage gate")
        if not isinstance(self.fusion_method, str) or self.fusion_method not in {"rrf", "relative_score"}:
            raise ValueError("invalid fusion method")
        if (type(self.lexical_fusion_weight) not in (int, float)
                or not math.isfinite(self.lexical_fusion_weight)
                or not 0 < self.lexical_fusion_weight <= 10):
            raise ValueError("lexical_fusion_weight must be finite numeric in (0, 10]")
        if (type(self.section_fusion_weight) not in (int, float)
                or not math.isfinite(self.section_fusion_weight)
                or not 0 < self.section_fusion_weight <= 10):
            raise ValueError("section_fusion_weight must be finite numeric in (0, 10]")
        if (type(self.lexical_folded_boost) not in (int, float)
                or not math.isfinite(self.lexical_folded_boost)
                or not 0.0 <= self.lexical_folded_boost <= 1.0):
            raise ValueError("lexical_folded_boost must be finite numeric in [0, 1]")
        if type(self.bridge_seeds) is not int or not 0 <= self.bridge_seeds <= 4:
            raise ValueError("bridge_seeds must be an integer in 0..4")
        if self.bridge_seeds and "lexical" not in self.arms:
            raise ValueError("bridge_seeds requires the lexical arm")
        if type(self.lexical_probe_limit) is not int or not 0 <= self.lexical_probe_limit <= 4:
            raise ValueError("lexical_probe_limit must be an integer in 0..4")
        if type(self.lexical_probe_hits) is not int or not 1 <= self.lexical_probe_hits <= 4:
            raise ValueError("lexical_probe_hits must be an integer in 1..4")
        if (type(self.probe_seed_limit) is not int or not 0 <= self.probe_seed_limit <= 4
                or type(self.seed_limit) is not int or self.probe_seed_limit > self.seed_limit - 1
                or (self.probe_seed_limit > 0 and self.lexical_probe_limit == 0)):
            raise ValueError("probe_seed_limit must be 0..4, below seed_limit, and enabled by lexical probes")
        if not isinstance(self.context_expansion, str) or self.context_expansion not in {"neighbors", "parent_then_neighbors"}:
            raise ValueError("invalid context expansion policy")
        if (not isinstance(self.seed_selection, str) or self.seed_selection not in {"ranked", "mmr"}
                or type(self.mmr_weight) not in (float, int)
                or not 0 <= self.mmr_weight <= 1):
            raise ValueError("invalid seed selection/MMR weight")
        if (not isinstance(self.arms, tuple) or not self.arms or len(set(self.arms)) != len(self.arms)
                or set(self.arms) - {"dense", "lexical", "structure", "section"}):
            raise ValueError("unique supported retrieval arms required")
        limits = {"recall_per_arm": (1, 200), "fusion_limit": (1, 500), "rerank_limit": (1, 100),
            "seed_limit": (1, 50), "context_tokens": (8, 32768), "rrf_constant": (1, 1000),
            "neighbor_radius": (0, 3), "linked_unit_limit": (0, 20), "soft_deadline_ms": (1, 60000)}
        for name, (low, high) in limits.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"invalid {name}")
        if not self.seed_limit <= self.rerank_limit <= self.fusion_limit:
            raise ValueError("seed_limit <= rerank_limit <= fusion_limit required")
        for name in ("decompose_comparisons", "balance_facets", "enable_recovery", "accent_fallback",
                     "compact_seed_reservation", "extend_continuations"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be bool")


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _authorization(callback, known):
    if not callable(callback):
        raise PermissionError("fresh authorization callback is required")
    try:
        value = callback()
    except AccessChangedError:
        raise
    except Exception:
        raise PermissionError("current authorization could not be verified") from None
    if not isinstance(value, set):
        raise PermissionError("authorization must return known current child IDs")
    # The provider may mutate and reuse the same set between checks.
    snapshot = set(value)
    if any(not isinstance(x, str) for x in snapshot) or not snapshot <= known:
        raise PermissionError("authorization must return known current child IDs")
    return snapshot


def authorize(callback, known):
    """Validate a fresh authorized child-ID snapshot for query serving."""
    return _authorization(callback, known)


class TextRetriever:
    def __init__(self, bundles, *, sources, generation_dir, encoder, chunk_counter,
                 context_counter=None, config=None, reranker=None, dense_backend=None,
                 load_vectors: bool | None = None, chunk_validation="fast",
                 _copy_bundles: bool = True):
        # "fast" rechecks every span, hash, partition, reference, real token
        # count and eligibility rule; "full" also re-derives each boundary
        # with the splitter. Corpora are fully validated when they are built.
        import numpy as np
        self.np, self.encoder, self.reranker = np, encoder, reranker
        if dense_backend is not None and (
            not callable(getattr(dense_backend, "search", None))
            or not isinstance(getattr(dense_backend, "identity", None), dict)
        ):
            raise ValueError("invalid dense backend")
        self.dense_backend = dense_backend
        self.config = RetrievalConfig() if config is None else config
        if not isinstance(self.config, RetrievalConfig):
            raise ValueError("RetrievalConfig required")
        effective_load_vectors = (
            (dense_backend is None or self.config.seed_selection == "mmr")
            if load_vectors is None
            else bool(load_vectors)
        )
        if not effective_load_vectors and self.config.seed_selection == "mmr":
            raise ValueError("seed_selection='mmr' requires dense vectors loaded")
        self.counter = context_counter or encoder.counter
        if self.counter.identity.get("unit") != "tokens":
            raise ValueError("real tokenizer required for retrieval context budgets")
        if _copy_bundles:
            bundles = copy.deepcopy(bundles)
        if not isinstance(bundles, list) or not bundles:
            raise ValueError("current source chunk bundles required")
        children, parents, bindings = {}, {}, {}
        source_ids = set()
        memo_counter = memoize_counter(chunk_counter)
        for bundle in bundles:
            sid = bundle["source_id"]
            if sid in source_ids or sid not in sources:
                raise ValueError("unique, current source texts required")
            source_ids.add(sid)
            errors = validate_chunking(bundle, sources[sid], memo_counter, level=chunk_validation)
            if errors:
                raise ValueError("current chunk export failed validation")
            for parent in bundle["parents"]:
                if parent["id"] in parents:
                    raise ValueError("duplicate parent ID")
                parents[parent["id"]] = parent
            for child in bundle["children"]:
                cid = child["id"]
                if cid in children:
                    raise ValueError("duplicate child ID")
                children[cid] = child
                bindings[cid] = {"chunk_id": cid, "source_id": sid,
                    "source_sha256": bundle["source_text_sha256"], "chunk_export_id": bundle["export_id"]}
        rows, vectors, profile, manifest = load_generation(
            generation_dir, load_vectors=effective_load_vectors
        )
        if not encoder_identities_compatible(profile.get("encoder"), getattr(encoder, "identity", None)):
            raise ValueError("query encoder differs from stored passage profile")
        stored_canaries = None
        canary_path = Path(generation_dir) / "canary.json"
        if canary_path.exists():
            try:
                canary_payload = json.loads(canary_path.read_bytes())
                if isinstance(canary_payload, dict) and isinstance(canary_payload.get("vectors"), list):
                    stored_canaries = canary_payload["vectors"]
            except (OSError, ValueError):
                stored_canaries = []
        if stored_canaries is None and profile.get("canary_vector") is not None:
            stored_canaries = profile.get("canary_vector")
        self._stored_canaries = stored_canaries
        if self._stored_canaries is not None and not canary_vectors_compatible(
            self._stored_canaries, compute_canary_vectors(encoder)
        ):
            raise ValueError("query encoder canary vector differs from stored passage profile")
        expected_ids = {cid for cid, c in children.items() if c["retrieval_eligible"]}
        if {r["chunk_id"] for r in rows} != expected_ids:
            raise ValueError("index does not cover exactly current eligible chunks")
        prefix = encoder.identity.get("passage_prefix", "")
        same_counter = dict(memo_counter.identity) == dict(input_counter(encoder).identity)
        self._search_text_tokens: dict[str, int] = {}
        self._has_matching_child_tokens = (
            dict(self.counter.identity) == dict(input_counter(encoder).identity)
        )
        for row in rows:
            cid = row["chunk_id"]
            search_text = children[cid]["search_text"]
            text = prefix + search_text
            input_tokens = (
                memo_counter.count(search_text)
                if same_counter
                else encoder.counter.count(text)
            )
            self._search_text_tokens[cid] = input_tokens
            expected = {**bindings[cid], "embedding_input_sha256": _sha(text),
                        "input_tokens": input_tokens}
            if any(row.get(k) != v for k, v in expected.items()):
                raise ValueError("index source/input/token binding differs from current chunks")
        # The generation is immutable. Runtime candidates are indexed by its row
        # order, never by a separately sorted chunk registry.
        self.children, self.parents = children, parents
        self.bundle = {"children": list(children.values()), "parents": list(parents.values())}
        self.row_ids = [r["chunk_id"] for r in rows]
        self.position = {cid: i for i, cid in enumerate(self.row_ids)}
        # Reuse only an identical authorized, eligible and scoped row set.
        # _LexicalIndexCache holds only a weakref to self, exposing .cache_info() without a ref cycle.
        self._lexical_index = _LexicalIndexCache(self, maxsize=32)
        self._path_anchors = {
            cid: anchors(" > ".join(c.get("context_path", c["section_path"])) + " " + c.get("unit_label", ""))
            for cid, c in children.items()
        }
        self._child_anchors = self._path_anchors
        self._section_path_anchors = {
            cid: anchors(" > ".join(c["section_path"]))
            for cid, c in children.items()
        }
        self._section_terms = {
            cid: frozenset(
                normalize_vi_orthography(t) for t in topic_terms(" > ".join(c["section_path"]))
                if len(t) >= 2 and not t.isdigit()
            )
            for cid, c in children.items()
        }
        self._child_section_topics = self._section_terms
        self._exercise_anchors = {cid: exercise_anchors(c) for cid, c in children.items()}
        self._page_anchors = {}
        for cid, c in children.items():
            page_nums: set[int] = set()
            raw_page = c.get("page")
            if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page > 0:
                page_nums.add(raw_page)
            for span in c.get("source_spans") or ():
                if isinstance(span, dict):
                    sp_page = span.get("page")
                    if isinstance(sp_page, int) and not isinstance(sp_page, bool) and sp_page > 0:
                        page_nums.add(sp_page)
            self._page_anchors[cid] = {
                pair for p in page_nums for pair in (("trang", str(p)), ("page", str(p)))
            }
        # Children of one logical unit (task, example, definition), in bundle order.
        self._unit_members = defaultdict(list)
        for cid, child in children.items():
            if child.get("unit_id"):
                self._unit_members[(child["source_id"], child["unit_id"])].append(cid)
        self._by_source_relation = {k: list(v) for k, v in self._unit_members.items()}
        self.dimension = int(profile["dimension"])
        self.vectors = vectors if effective_load_vectors else None
        self.profile = profile
        self.identity = {"version": RETRIEVAL_VERSION, "profile_id": profile_id(profile),
            "compatibility_profile_id": compatibility_profile_id(profile),
            "ordered_ids_sha256": manifest["ordered_ids_sha256"], "config": asdict(self.config),
            "chunk_counter": copy.deepcopy(chunk_counter.identity),
            "context_counter": copy.deepcopy(self.counter.identity),
            "reranker": copy.deepcopy(reranker.identity) if reranker else None}
        if dense_backend is not None:
            self.identity["dense_backend"] = copy.deepcopy(dense_backend.identity)
        if self.config.passage_strategy in {"cross_encoder", "sentence_lexical"}:
            from ..packing.semantic_packing import SEMANTIC_PACKING_VERSION
            self.identity["semantic_packing"] = SEMANTIC_PACKING_VERSION

    def _build_lexical_index(self, eligible, fold_accents):
        return FieldedBM25([self.children[cid] for cid in self.row_ids if cid in eligible],
                           fold_accents=fold_accents)

    def _query_vector(self, text, cache, stats=None):
        key = (self.identity["profile_id"], text)
        with _QUERY_VECTOR_CACHE_LOCK:
            cached = cache.get(key)
        np = self.np
        if cached is not None:
            if (not isinstance(cached, np.ndarray) or cached.shape != (self.dimension,)
                    or cached.dtype != np.float32 or not np.isfinite(cached).all()
                    or not .999 <= np.linalg.norm(cached) <= 1.001):
                raise ValueError("invalid cached query vector; refusing mismatched/corrupt search")
            return cached
        encoded = self.encoder.encode([text], role="query", batch_size=1)
        vectors, enc_stats = encoded if isinstance(encoded, tuple) else (encoded, {})
        if (not isinstance(vectors, np.ndarray) or vectors.shape != (1, self.dimension)
                or vectors.dtype != np.float32 or not np.isfinite(vectors).all()
                or not .999 <= np.linalg.norm(vectors[0]) <= 1.001):
            raise ValueError("invalid query vector; refusing mismatched/corrupt search")
        if stats is not None:
            stats["computed"] = stats.get("computed", 0) + 1
            if isinstance(enc_stats, dict) and enc_stats.get("truncated_queries"):
                stats["truncated"] = stats.get("truncated", 0) + int(enc_stats["truncated_queries"])
        vec = np.array(vectors[0], copy=True)
        vec.setflags(write=False)
        with _QUERY_VECTOR_CACHE_LOCK:
            existing = cache.get(key)
            if existing is not None:
                if (not isinstance(existing, np.ndarray) or existing.shape != (self.dimension,)
                        or existing.dtype != np.float32 or not np.isfinite(existing).all()
                        or not .999 <= np.linalg.norm(existing) <= 1.001):
                    raise ValueError("invalid cached query vector; refusing mismatched/corrupt search")
                return existing
            cache[key] = vec
        return vec

    def _query_vector_for(self, query, raw_query, cache, stats=None):
        chosen = query
        if raw_query and raw_query != query:
            counter = getattr(self.encoder, "counter", None)
            max_tokens = getattr(self.encoder, "identity", {}).get("max_input_tokens")
            if counter is not None and isinstance(max_tokens, int) and max_tokens > 0:
                try:
                    if counter.count(query) > max_tokens:
                        chosen = raw_query
                        if stats is not None:
                            stats["dropped_context_hint"] = stats.get("dropped_context_hint", 0) + 1
                except (ValueError, TypeError):
                    pass
        try:
            return self._query_vector(chosen, cache, stats=stats)
        except ValueError:
            if raw_query and chosen != raw_query:
                if stats is not None:
                    stats["dropped_context_hint"] = stats.get("dropped_context_hint", 0) + 1
                return self._query_vector(raw_query, cache, stats=stats)
            raise

    def _collect(self, plan, eligible, lexical, request, depth, cache, folded=None, *,
                 include_trace=True, query_vector_stats=None, dense_backend=None):
        children = [self.children[cid] for cid in self.row_ids if cid in eligible]
        id_set = {c["id"] for c in children}
        doc_version_ids = sorted({c["source_id"] for c in children if c.get("source_id")})
        active_backend = dense_backend if dense_backend is not None else self.dense_backend
        arms = []
        accent_trace = []
        probe_lexical = lexical
        for qi, query in enumerate(plan["queries"]):
            raw_query = plan["raw_queries"][qi]
            dense, lex = {}, {}
            if "dense" in self.config.arms:
                qvec = self._query_vector_for(query, raw_query, cache, stats=query_vector_stats)
                if active_backend is not None:
                    raw_hits = active_backend.search(
                        qvec, document_version_ids=doc_version_ids, limit=depth
                    )
                    for cid, score in raw_hits:
                        if cid not in id_set:
                            continue
                        fscore = float(score)
                        if cid not in dense or fscore > dense[cid]:
                            dense[cid] = fscore
                    ranked = sorted(dense, key=lambda cid: (-dense[cid], cid))
                else:
                    if self.vectors is None:
                        raise ValueError("dense vectors unloaded without dense_backend")
                    if len(children) == len(self.row_ids):
                        ids = self.row_ids
                        values = self.vectors @ qvec
                    else:
                        ids = [c["id"] for c in children]
                        indices = [self.position[cid] for cid in ids]
                        values = self.vectors[indices] @ qvec
                    dense = dict(zip(ids, (float(x) for x in values)))
                    ranked = sorted(ids, key=lambda cid: (-dense[cid], cid))
                arms.append(("dense", qi, [(cid, dense[cid]) for cid in ranked[:depth]]))
            if "lexical" in self.config.arms or "section" in self.config.arms:
                lex = dict(lexical.rank(query))
                lexical_arm = "lexical"
                probe_tokens, all_unaccented = _accent_fallback_probe_tokens(raw_query)
                if self.config.accent_fallback and folded is not None and probe_tokens:
                    probe_text = " ".join(probe_tokens)
                    original_matches = lexical.matched_term_count(probe_text)
                    folded_matches = folded.matched_term_count(probe_text)
                    probe_set = set(probe_tokens)
                    has_unmatched_ascii = (
                        not all_unaccented
                        and any(
                            tok in probe_set
                            and not any(
                                tok in postings for _, _, postings in lexical.fields.values()
                            )
                            for tok in set(lexical.query_terms(raw_query))
                        )
                    )
                    def _body_df_sum(idx_obj: FieldedBM25, text: str) -> int:
                        _, _, body_postings = idx_obj.fields["body"]
                        return sum(len(body_postings.get(t, ())) for t in set(idx_obj.query_terms(text)))

                    used = (
                        (
                            folded_matches > original_matches
                            or (
                                all_unaccented
                                and len(probe_tokens) >= 2
                                and folded_matches >= 2
                                and _body_df_sum(folded, probe_text) > _body_df_sum(lexical, probe_text) * 1.5
                            )
                        )
                        if (all_unaccented or has_unmatched_ascii)
                        else (
                            folded_matches - original_matches >= 2
                            or (
                                folded_matches > original_matches
                                and original_matches == 0
                                and len(probe_tokens) >= 2
                            )
                        )
                    )
                    accent_trace.append({"query_index": qi, "original_matched_terms": original_matches,
                        "folded_matched_terms": folded_matches, "applied": used})
                    if used:
                        # Replace a weaker lexical representation, rather than
                        # giving the lexical family two votes in RRF. The dense
                        # query, source text, units and citations stay original.
                        lex = dict(folded.rank(query))
                        lexical_arm = "lexical_accent_fallback"
                        if qi == 0:
                            probe_lexical = folded
                if (lexical_arm == "lexical" and folded is not None
                        and self.config.lexical_folded_boost > 0.0):
                    boost = float(self.config.lexical_folded_boost)
                    blended = dict(lex)
                    for cid, fscore in folded.rank(query):
                        blended[cid] = blended.get(cid, 0.0) + boost * fscore
                    lex = dict(sorted(blended.items(), key=lambda item: (-item[1], item[0])))
                if "lexical" in self.config.arms:
                    arms.append((lexical_arm, qi, list(lex.items())[:depth]))
                if self.config.bridge_seeds and qi == 0:
                    # Second evidence for two-hop questions: one extra RRF arm
                    # per seed, from the same authorized lexical statistics.
                    bridge_index = folded if lexical_arm == "lexical_accent_fallback" else lexical
                    rankings, _ = bridge_rankings(
                        bridge_index, query, list(lex),
                        lambda cid: self.children[cid].get("index_body", self.children[cid]["text"]),
                        seeds=self.config.bridge_seeds)
                    arms.extend(("lexical_bridge", qi, ranking[:depth]) for ranking in rankings)
            if "structure" in self.config.arms:
                wanted = set(plan["query_anchors"][qi])
                page_wanted = {a for a in wanted if a[0] in _PAGE_ANCHOR_LABELS}
                structural_wanted = {a for a in wanted if a[0] not in _PAGE_ANCHOR_LABELS}
                if not structural_wanted and page_wanted:
                    matches = [
                        cid
                        for cid in eligible
                        if (page_wanted & self._page_anchors[cid])
                        or (page_wanted <= self._path_anchors[cid])
                    ]
                else:
                    explicit_tasks = explicit_exercise_query_anchors(structural_wanted)
                    all_tasks = exercise_query_anchors(structural_wanted)
                    remaining = {a for a in structural_wanted if not exercise_query_anchors([a])}
                    task_matches = [
                        cid for cid in eligible
                        if all_tasks and all_tasks <= self._exercise_anchors[cid]
                        and remaining <= self._path_anchors[cid]
                    ]
                    path_matches = [
                        cid for cid in eligible
                        if structural_wanted and structural_wanted <= self._path_anchors[cid]
                    ]
                    if explicit_tasks or _SOLVE_BAI_RE.search(raw_query):
                        # Explicit exercise anchors ("Bài tập 3", "Câu 2", "Giải bài 2") prefer exercises.
                        matches = task_matches or path_matches
                    elif all_tasks:
                        # Prefer lesson matches only when query carries explicit theory cues or matches
                        # >=2 section topic words; bare "Bài N" keeps exercise precedence.
                        lesson_matches = [
                            cid for cid in eligible
                            if structural_wanted <= self._section_path_anchors[cid]
                            and self.children[cid].get("unit_kind") != "exercise"
                        ]
                        q_topic = {
                            normalize_vi_orthography(t)
                            for t in topic_terms(raw_query)
                            if len(t) >= 2 and not t.isdigit() and t not in {"bài", "bai", "trang", "page"}
                        }
                        wants_lesson = bool(lesson_matches) and (
                            bool(_LESSON_CUE_RE.search(raw_query))
                            or any(len(q_topic & self._section_terms[cid]) >= 2 for cid in lesson_matches)
                        )
                        matches = lesson_matches if wants_lesson else (task_matches or path_matches)
                    else:
                        matches = path_matches
                    if page_wanted and matches:
                        page_filtered = [
                            cid
                            for cid in matches
                            if (page_wanted & self._page_anchors[cid])
                            or (page_wanted <= self._path_anchors[cid])
                        ]
                        if page_filtered:
                            matches = page_filtered
                matches.sort(key=lambda cid: (-lex.get(cid, 0), -dense.get(cid, 0), cid))
                effective_count = max(len(structural_wanted), 1 if page_wanted else 0)
                arms.append(("structure", qi, [(cid, float(effective_count)) for cid in matches[:depth]]))
            if "section" in self.config.arms:
                raw_wanted = {
                    normalize_vi_orthography(t) for t in topic_terms(raw_query)
                    if len(t) >= 2 and not t.isdigit()
                }
                wanted = raw_wanted or {
                    normalize_vi_orthography(t) for t in topic_terms(query)
                    if len(t) >= 2 and not t.isdigit()
                }
                min_overlap = 1 if len(wanted) <= 1 else 2
                groups = defaultdict(list)
                group_score = {}
                for child in children:
                    sec_terms = self._section_terms[child["id"]]
                    overlap = len(wanted & sec_terms)
                    if overlap >= min_overlap and sec_terms and (overlap / len(sec_terms)) >= 0.4:
                        key = (child["source_id"], child["section_id"])
                        groups[key].append(child["id"])
                        group_score[key] = overlap
                section_hits = []
                for key in sorted(groups, key=lambda k: (-group_score[k], k)):
                    best = sorted(groups[key], key=lambda cid: (-lex.get(cid, 0), -dense.get(cid, 0), cid))[:2]
                    section_hits.extend((cid, float(group_score[key])) for cid in best)
                arms.append(("section", qi, section_hits[:depth]))
            # A focus is a preference, never a replacement for globally allowed
            # recall. Explicit scope_source_ids, unlike focus, is a hard scope.
            if request.focus_source_ids:
                for name, idx, ranking in list(arms):
                    if idx == qi and name in {"dense", "lexical", "lexical_accent_fallback"}:
                        all_scores = dense if name == "dense" else lex
                        focused = [(cid, score) for cid, score in all_scores.items()
                                   if self.children[cid]["source_id"] in request.focus_source_ids]
                        focused.sort(key=lambda item: (-item[1], item[0]))
                        arms.append(("focus_" + name, qi, focused[:depth]))
        ordered = fuse_rankings(arms, method=self.config.fusion_method,
                                rrf_constant=self.config.rrf_constant,
                                lexical_weight=self.config.lexical_fusion_weight,
                                section_weight=self.config.section_fusion_weight)
        direct_matches = {cid for name, qi, ranking in arms if name == "structure" and qi == 0
                          for cid, _ in ranking}
        if direct_matches:
            ordered.sort(key=lambda row: row["id"] not in direct_matches)
        selected = ordered[:self.config.fusion_limit]
        trace = {
            "depth": depth, "arms": [{"arm": a, "query_index": qi, "count": len(r)} for a, qi, r in arms],
            "union_count": len(ordered),
            "candidate_child_ids": [c["id"] for c in ordered] if include_trace else [],
            "accent_fallback": accent_trace,
            "fusion_method": self.config.fusion_method,
            "lexical_fusion_weight": self.config.lexical_fusion_weight,
            "fused": copy.deepcopy(selected) if include_trace else []}
        probe_order = []
        if self.config.lexical_probe_limit:
            if probe_lexical is None:
                probe_trace = {"status": "skipped", "reason": "no_lexical_index",
                    "known_body_term_count": 0, "probes": [],
                    "evicted_tail_child_ids": [], "skipped_probe_child_ids": []}
                selected_order = []
            else:
                probes, hits, probe_trace = probe_candidates(request.query, probe_lexical,
                    limit=self.config.lexical_probe_limit, hits=self.config.lexical_probe_hits)
                selected, probe_trace, selected_order = augment_fused(selected, hits, probes,
                    fusion_limit=self.config.fusion_limit, seed_limit=self.config.seed_limit,
                    trace=probe_trace)
            base_ids = [c["id"] for c in ordered]
            recalled_probe_ids = [hit["child_id"] for probe in probe_trace.get("probes", [])
                                  for hit in probe.get("hits", [])]
            candidate_ids = list(dict.fromkeys(base_ids + recalled_probe_ids))
            auxiliary_count = sum(c.get("candidate_origin") == "lexical_probe" for c in selected)
            trace.update(base_union_count=len(ordered), union_count=len(candidate_ids),
                candidate_child_ids=candidate_ids if include_trace else [],
                fused=copy.deepcopy(selected) if include_trace else [], probes=probe_trace,
                probe_seed_candidate_order=selected_order,
                probe_candidate_count=auxiliary_count,
                recalled_probe_hit_count=len(set(recalled_probe_ids)))
            probe_order = selected_order
        return selected, trace

    def _rank_and_pack(self, fused, plan, eligible, *, query, raw_query=None, deadline, trace,
                       packing_allowed=None, skip_rerank=False, include_trace=True):
        config, np = self.config, self.np
        ranked = list(fused)
        rerank_trace = {"status": "not_configured", "count": 0}
        if self.reranker and ranked:
            if skip_rerank:
                rerank_trace["status"] = "skipped_by_caller"
            elif time.perf_counter() >= deadline:
                rerank_trace["status"] = "skipped_soft_deadline"
            else:
                head = ranked[:config.rerank_limit]
                candidate_texts = [self.children[c["id"]]["search_text"] for c in head]
                used_raw_query = False
                try:
                    try:
                        scores, stats = self.reranker.score(query, candidate_texts)
                        batch_ok = True
                    except PairBudgetError:
                        batch_ok = False
                        if raw_query and raw_query != query:
                            try:
                                scores, stats = self.reranker.score(raw_query, candidate_texts)
                                used_raw_query = True
                                batch_ok = True
                            except PairBudgetError:
                                batch_ok = False
                    if batch_ok:
                        if (not isinstance(scores, np.ndarray) or scores.shape != (len(head),)
                                or not np.isfinite(scores).all()):
                            raise ValueError("invalid reranker output")
                        rescored = [{**c, "reranker_score": float(s)} for c, s in zip(head, scores)]
                        rescored.sort(key=lambda c: (-c["reranker_score"], -c["fusion_score"], c["id"]))
                        ranked = rescored + ranked[config.rerank_limit:]
                        rerank_trace = {"status": "applied", "count": len(head), "stats": stats}
                        if used_raw_query:
                            rerank_trace["used_raw_query"] = True
                    else:
                        query_for_single = raw_query if raw_query else query
                        if query_for_single == raw_query and raw_query != query:
                            used_raw_query = True
                        single_scores: list[float | None] = [None] * len(candidate_texts)
                        single_stats: dict = {"items": 0, "max_pair_tokens_observed": 0}
                        skipped_budget = 0
                        skipped_deadline = 0
                        skipped_error = 0
                        deadline_hit = False
                        batched_prefilter_done = False

                        fits_fn = getattr(self.reranker, "fits_pair_budget", None)
                        if callable(fits_fn):
                            if time.perf_counter() >= deadline:
                                deadline_hit = True
                                skipped_deadline = len(candidate_texts)
                            else:
                                fitting_indices = [
                                    idx for idx, txt in enumerate(candidate_texts)
                                    if fits_fn(query_for_single, txt)
                                ]
                                pre_skipped_budget = len(candidate_texts) - len(fitting_indices)
                                if len(fitting_indices) < 2:
                                    raise PairBudgetError("too few candidates fit cross-encoder pair budget")
                                try:
                                    f_scores, f_stat = self.reranker.score(
                                        query_for_single, [candidate_texts[idx] for idx in fitting_indices]
                                    )
                                    if (not isinstance(f_scores, np.ndarray)
                                            or f_scores.shape != (len(fitting_indices),)
                                            or not np.isfinite(f_scores).all()):
                                        raise ValueError("invalid reranker output")
                                    for pos_i, orig_idx in enumerate(fitting_indices):
                                        single_scores[orig_idx] = float(f_scores[pos_i])
                                    skipped_budget = pre_skipped_budget
                                    single_stats = dict(f_stat) if isinstance(f_stat, dict) else {
                                        "items": len(fitting_indices),
                                        "max_pair_tokens_observed": 0,
                                    }
                                    batched_prefilter_done = True
                                except PairBudgetError:
                                    batched_prefilter_done = False

                        if not batched_prefilter_done and not deadline_hit:
                            for idx, cand_text in enumerate(candidate_texts):
                                if time.perf_counter() >= deadline:
                                    deadline_hit = True
                                    skipped_deadline = len(candidate_texts) - idx
                                    break
                                try:
                                    s_arr, s_stat = self.reranker.score(query_for_single, [cand_text])
                                    if (isinstance(s_arr, np.ndarray) and s_arr.shape == (1,)
                                            and np.isfinite(s_arr).all()):
                                        single_scores[idx] = float(s_arr[0])
                                        single_stats["items"] += 1
                                        single_stats["max_pair_tokens_observed"] = max(
                                            single_stats["max_pair_tokens_observed"],
                                            int((s_stat or {}).get("max_pair_tokens_observed", 0)),
                                        )
                                    else:
                                        skipped_error += 1
                                except PairBudgetError:
                                    skipped_budget += 1
                                except (ValueError, RuntimeError):
                                    skipped_error += 1

                        scored_indices = [idx for idx, val in enumerate(single_scores) if val is not None]
                        if len(scored_indices) < 2:
                            if deadline_hit:
                                rerank_trace = {
                                    "status": "skipped_soft_deadline",
                                    "count": len(scored_indices),
                                    "skipped_deadline": skipped_deadline,
                                }
                                if skipped_budget:
                                    rerank_trace["skipped_budget"] = skipped_budget
                                scored_indices = []
                            else:
                                raise PairBudgetError("too few candidates fit cross-encoder pair budget")
                        if scored_indices:
                            scored_order = sorted(
                                scored_indices,
                                key=lambda idx: (-single_scores[idx], -head[idx]["fusion_score"], head[idx]["id"]),
                            )
                            scored_rows = [
                                {**head[idx], "reranker_score": single_scores[idx]}
                                for idx in scored_order
                            ]
                            unscored_rows = [
                                head[idx] for idx in range(len(head)) if single_scores[idx] is None
                            ]
                            ranked = scored_rows + unscored_rows + ranked[config.rerank_limit:]
                            rerank_trace = {
                                "status": "applied_partial" if len(scored_indices) < len(head) else "applied",
                                "count": len(scored_indices),
                                "skipped_budget": skipped_budget,
                                "stats": single_stats,
                            }
                            if skipped_deadline:
                                rerank_trace["skipped_deadline"] = skipped_deadline
                            if skipped_error:
                                rerank_trace["skipped_error"] = skipped_error
                            if used_raw_query:
                                rerank_trace["used_raw_query"] = True
                except Exception as error:
                    # No score-scale mixing and no silent truncation. The whole
                    # candidate set retains RRF order on a declared fallback.
                    rerank_trace = {"status": "failed_fallback_rrf" if config.fusion_method == "rrf"
                                    else "failed_fallback_fusion", "count": len(head),
                        "reason": "pair_budget" if isinstance(error, PairBudgetError) else "invalid_output_or_runtime"}
        direct = {row["id"] for row in ranked if any(
            m["arm"] == "structure" and m["query_index"] == 0 for m in row["matches"])}
        if direct:
            ranked.sort(key=lambda row: row["id"] not in direct)
        seed_ids = [c["id"] for c in ranked[:config.seed_limit]]
        if config.seed_selection == "mmr" and ranked:
            pool_ids = [c["id"] for c in ranked[:config.rerank_limit]]
            seed_ids = mmr_ids(pool_ids, self.vectors[[self.position[cid] for cid in pool_ids]],
                               count=config.seed_limit, weight=config.mmr_weight)
            if direct:
                seed_ids = list(dict.fromkeys([ranked[0]["id"], *seed_ids]))[:config.seed_limit]
        applied_queries = {
            t["query_index"] for t in trace.get("accent_fallback", []) if t.get("applied")
        }

        def facet_folds(facet_text):
            if not applied_queries:
                return False
            qi = plan["raw_queries"].index(facet_text) if facet_text in plan["raw_queries"] else 0
            return qi in applied_queries or (
                0 in applied_queries and bool(_accent_fallback_probe_tokens(facet_text)[0])
            )

        if config.balance_facets and ranked and plan["facets"]:
            preferred = seed_ids
            seed_ids = [ranked[0]["id"]]
            pool = ranked[:config.rerank_limit]
            for facet in plan["facets"]:
                if len(seed_ids) >= config.seed_limit:
                    break
                fold_facet = facet_folds(facet)
                if facet_supported(facet, [self.children[cid] for cid in seed_ids], fold_accents=fold_facet):
                    continue
                match = next((c["id"] for c in pool
                              if facet_supported(facet, [self.children[c["id"]]], fold_accents=fold_facet)), None)
                if match and match not in seed_ids:
                    seed_ids.append(match)
            seed_ids = list(dict.fromkeys(seed_ids + preferred + [c["id"] for c in ranked]))[:config.seed_limit]
        probe_selected, displaced = [], []
        if config.probe_seed_limit:
            pre_probe_seeds = list(seed_ids)
            ranked_ids = {row["id"] for row in ranked}
            probe_order = [cid for cid in trace.get("probe_seed_candidate_order", [])
                           if cid in eligible and cid in ranked_ids]
            protected = [pre_probe_seeds[0]] if pre_probe_seeds else []
            pre_probe_set = set(pre_probe_seeds)
            for cid in probe_order:
                if cid not in pre_probe_set and cid not in probe_selected:
                    probe_selected.append(cid)
                    if len(probe_selected) >= config.probe_seed_limit:
                        break
            seed_ids = list(dict.fromkeys(protected + probe_selected + pre_probe_seeds +
                                           [row["id"] for row in ranked]))[:config.seed_limit]
            displaced = [cid for cid in pre_probe_seeds if cid not in seed_ids]
        # Related task parts are secondary seeds; never authorize opaque held
        # content, synthesize relationships, or displace fitting primary seeds.
        related = []
        for cid in seed_ids:
            child = self.children[cid]
            if not child.get("unit_id"):
                continue
            for other in self._unit_members[(child["source_id"], child["unit_id"])]:
                if other in eligible and other not in seed_ids and other not in related:
                    if len(related) < config.linked_unit_limit:
                        related.append(other)
        context, passage_trace = None, {"status": "not_configured"}
        if config.context_selection == "passages":
            gate_applied = (config.passage_gate == "always" or any(
                item.get("query_index") == 0 and item.get("applied") is True
                for item in trace.get("accent_fallback", [])))
            if gate_applied:
                pool = seed_ids + related if config.passage_pool == "seeds" else [c["id"] for c in ranked]
                fold = any(t["query_index"] == 0 and t["applied"] for t in trace.get("accent_fallback", []))
                deadline_exceeded = time.perf_counter() >= deadline
                passage_reranker = None if (skip_rerank or deadline_exceeded) else self.reranker
                context, passage_trace = passage_context(self.bundle, pool, query=query,
                    allowed_child_ids=eligible, counter=self.counter, max_tokens=config.context_tokens,
                    max_passages=config.seed_limit, fold_accents=fold, primary_seed_ids=seed_ids + related,
                    paragraph_window=config.passage_window, bigrams=config.passage_bigrams,
                    strategy=config.passage_strategy, reranker=passage_reranker)
                if (
                    context is None
                    and config.passage_strategy == "cross_encoder"
                    and passage_trace.get("fallback_reason") == "cross_encoder_pair_budget"
                    and raw_query
                    and raw_query != query
                ):
                    context, passage_trace = passage_context(self.bundle, pool, query=raw_query,
                        allowed_child_ids=eligible, counter=self.counter, max_tokens=config.context_tokens,
                        max_passages=config.seed_limit, fold_accents=fold, primary_seed_ids=seed_ids + related,
                        paragraph_window=config.passage_window, bigrams=config.passage_bigrams,
                        strategy=config.passage_strategy, reranker=passage_reranker)
                    passage_trace["used_raw_query"] = True
                if (
                    context is None
                    and config.passage_strategy == "cross_encoder"
                    and self.reranker is not None
                    and passage_trace.get("fallback_reason") == "reranker_unavailable"
                ):
                    passage_trace["fallback_reason"] = (
                        "skipped_by_caller" if skip_rerank else "skipped_soft_deadline"
                    )
                passage_trace["status"] = "applied" if context is not None else "fallback_chunks"
                if config.passage_gate != "always":
                    passage_trace.update(gate=config.passage_gate, gate_applied=True)
            else:
                passage_trace = {"status": "skipped_gate", "gate": config.passage_gate,
                    "gate_applied": False}
            passage_trace["pool"] = config.passage_pool
        if context is None:
            # Oversized but complete formulas/tables of the same authorized scope
            # may sit next to a seed; they are never seeds themselves.
            context = expand_context(self.bundle, seed_ids + related,
                allowed_child_ids=packing_allowed if packing_allowed is not None else eligible,
                counter=self.counter, max_tokens=config.context_tokens, mode=config.context_expansion,
                neighbor_radius=config.neighbor_radius,
                compact_seed_reservation=config.compact_seed_reservation,
                child_token_counts=self._search_text_tokens if self._has_matching_child_tokens else None)
        if config.extend_continuations:
            from ..packing.continuation_context import extend_continuations
            context = extend_continuations(self.bundle, context,
                allowed_child_ids=packing_allowed if packing_allowed is not None else eligible,
                counter=self.counter, max_tokens=config.context_tokens)
        if isinstance(context, dict):
            context.setdefault("seed_child_ids", list(seed_ids))
        missing = [
            i for i, facet in enumerate(plan["facets"])
            if not facet_supported(facet, context["items"], fold_accents=facet_folds(facet))
        ]
        trace.update(rerank=rerank_trace, passage_selection=passage_trace,
                     ranked=copy.deepcopy(ranked) if include_trace else [],
                     primary_seeds=seed_ids,
                     related_unit_seeds=related, missing_lexical_facets=missing,
                     seed_selection=config.seed_selection,
                     mmr_weight=config.mmr_weight if config.seed_selection == "mmr" else None)
        if config.probe_seed_limit:
            trace.update(probe_selected_seed_ids=probe_selected, displaced_seed_ids=displaced)
        return ranked, context, missing

    def retrieve(self, request: SearchRequest, *, authorize, query_vector_cache: dict | None = None,
                 skip_rerank: bool = False, include_trace: bool = True,
                 soft_deadline_ms: float | None = None, dense_backend=None,
                 expand_shorthand: bool = False, subject_hint: str | None = None):
        started = time.perf_counter()
        if query_vector_cache is not None and not isinstance(query_vector_cache, dict):
            raise ValueError("query_vector_cache must be a dict")
        if type(skip_rerank) is not bool or type(include_trace) is not bool or type(expand_shorthand) is not bool:
            raise ValueError("skip_rerank, include_trace, and expand_shorthand must be bool")
        if dense_backend is not None and (
            not callable(getattr(dense_backend, "search", None))
            or not isinstance(getattr(dense_backend, "identity", None), dict)
        ):
            raise ValueError("invalid dense backend")
        if soft_deadline_ms is not None and (
            isinstance(soft_deadline_ms, bool)
            or not isinstance(soft_deadline_ms, (int, float))
            or not math.isfinite(soft_deadline_ms)
            or soft_deadline_ms <= 0
        ):
            raise ValueError("soft_deadline_ms must be a positive number")
        if not encoder_identities_compatible(getattr(self.encoder, "identity", None), self.profile.get("encoder")):
            raise ValueError("query encoder profile changed after index binding")
        if self._stored_canaries is not None and not canary_vectors_compatible(
            self._stored_canaries, compute_canary_vectors(self.encoder)
        ):
            raise ValueError("query encoder canary vector drifted after index binding")
        if (self.reranker.identity if self.reranker else None) != self.identity["reranker"]:
            raise ValueError("reranker profile changed after index binding")
        if asdict(self.config) != self.identity["config"] or self.counter.identity != self.identity["context_counter"]:
            raise ValueError("retrieval configuration/counter changed after index binding")
        plan = make_plan(request, decompose_comparisons=self.config.decompose_comparisons,
                         accent_fallback=self.config.accent_fallback,
                         expand_shorthand=expand_shorthand,
                         subject_hint=subject_hint)
        allowed = _authorization(authorize, set(self.children))
        raw_eligible = {cid for cid in allowed if self.children[cid]["retrieval_eligible"]
            and (request.scope_source_ids is None or self.children[cid]["source_id"] in request.scope_source_ids)}
        scoped_eligible_count = len(raw_eligible)
        context_only = {cid for cid in allowed if self.children[cid].get("context_eligible")
            and (request.scope_source_ids is None or self.children[cid]["source_id"] in request.scope_source_ids)}
        packing_allowed = eligible_with_context(self.children, self.parents, raw_eligible | context_only)
        eligible = raw_eligible & packing_allowed
        effective_soft_deadline_ms = (
            float(soft_deadline_ms)
            if soft_deadline_ms is not None
            else self.config.soft_deadline_ms
        )
        deadline = started + effective_soft_deadline_ms / 1000
        trace = {"identity": copy.deepcopy(self.identity) if include_trace else {},
            "query_sha256": _sha(request.query),
            "plan": {"version": plan["version"], "basis": plan["basis"], "query_count": len(plan["queries"]),
                "query_sha256": [_sha(q) for q in plan["queries"]], "facet_count": len(plan["facets"]),
                "has_context_hint": plan["has_context_hint"], "anchor_count": len(plan["anchors"])},
            "eligible_count": len(eligible), "context_dependency_exclusions": scoped_eligible_count - len(eligible),
            "passes": [], "soft_deadline_is_hard_timeout": False}
        scope_key = frozenset(eligible)
        lexical = self._lexical_index(scope_key, False) if (
            {"lexical", "section"} & set(self.config.arms)) else None
        # Build alternate statistics only for queries with unaccented tokens over the
        # same authorized/scoped subset. Accented queries retain their exact route.
        folded = self._lexical_index(scope_key, True) if (lexical is not None
            and ((self.config.accent_fallback and any(_accent_fallback_probe_tokens(q)[0] for q in plan["raw_queries"]))
                 or self.config.lexical_folded_boost > 0.0)) else None
        cache = query_vector_cache if query_vector_cache is not None else {}
        query_vector_stats = {"computed": 0, "truncated": 0, "dropped_context_hint": 0}
        ranked = []
        context = {"context": "", "items": [], "budget_count": self.counter.count(""),
            "budget_unit": "tokens", "seed_child_ids": [], "skipped_budget_child_ids": []}
        for attempt in range(2 if self.config.enable_recovery else 1):
            if not eligible:
                break
            depth = min(200, self.config.recall_per_arm * (attempt + 1))
            begin = time.perf_counter()
            fused, stage = self._collect(plan, eligible, lexical, request, depth, cache, folded,
                                         include_trace=include_trace,
                                         query_vector_stats=query_vector_stats,
                                         dense_backend=dense_backend)
            stage["retrieval_ms"] = (time.perf_counter() - begin) * 1000
            ranked, context, missing = self._rank_and_pack(
                fused, plan, eligible, query=plan["queries"][0], raw_query=plan["raw_queries"][0],
                deadline=deadline, trace=stage, packing_allowed=packing_allowed,
                skip_rerank=skip_rerank, include_trace=include_trace)
            trace["passes"].append(stage)
            anchor_hit = any(any(m["arm"] == "structure" for m in c["matches"]) for c in ranked)
            next_depth = min(200, self.config.recall_per_arm * (attempt + 2))
            can_widen = next_depth > depth and len(eligible) > depth and any(a["count"] >= depth for a in stage["arms"])
            anchor_retry = bool(plan["anchors"] and not anchor_hit and "structure" not in self.config.arms)
            needs_recovery = can_widen and (bool(missing) or anchor_retry or not ranked)
            if not needs_recovery or time.perf_counter() >= deadline:
                break
        # Revocation may occur during CPU inference. Return no payload/trace if
        # authorization changed, instead of leaking stale context or candidate IDs.
        if _authorization(authorize, set(self.children)) != allowed:
            raise AccessChangedError("authorization changed during retrieval; discard and retry")
        flags = ["answerability_not_verified"]
        if trace["passes"] and trace["passes"][-1]["passage_selection"]["status"] == "fallback_chunks":
            flags.append("passage_selection_fallback_chunks")
        if trace["passes"] and trace["passes"][-1]["missing_lexical_facets"]:
            flags.append("missing_lexical_facet_support")
        if context["skipped_budget_child_ids"]:
            flags.append("candidates_omitted_by_context_budget")
        if trace["passes"]:
            rerank_status = trace["passes"][-1]["rerank"]["status"]
            if rerank_status in {"failed_fallback_rrf", "failed_fallback_fusion"}:
                flags.append("reranker_fallback_rrf" if rerank_status == "failed_fallback_rrf"
                             else "reranker_fallback_fusion")
            elif rerank_status == "skipped_soft_deadline":
                flags.append("reranker_skipped_soft_deadline")
            elif rerank_status == "applied_partial":
                flags.append("rerank_partial_fallback")
        if query_vector_stats["truncated"] > 0:
            flags.append("query_truncated_for_embedding")
        if time.perf_counter() >= deadline:
            flags.append("soft_deadline_exceeded")
        trace["total_ms"] = (time.perf_counter() - started) * 1000
        trace["query_embeddings_computed"] = query_vector_stats["computed"]
        trace["query_embeddings_truncated"] = query_vector_stats["truncated"]
        trace["query_context_hint_dropped"] = query_vector_stats["dropped_context_hint"]
        return {"version": RETRIEVAL_VERSION, "status": "retrieved_unverified" if context["items"] else "no_context",
            "ranked_child_ids": [c["id"] for c in ranked], "context": context, "flags": flags,
            "trace": trace, "grants_authorization": False, "certifies_answerability": False}
