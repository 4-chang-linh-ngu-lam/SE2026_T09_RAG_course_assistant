"""Parity checks for the extracted non-IDP RAG phases.

The tests use deterministic CPU-only helpers. They do not download an encoder
or call a generation service; model adapters are covered by their input and
identity contracts and remain optional at test time.
"""

from __future__ import annotations

import json
import importlib
import sys
from pathlib import Path

import numpy as np
import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
TOOLS_ROOT = REPOSITORY_ROOT / "tools"
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from services.rag.chunking import chunk_text as extracted_chunk_text  # noqa: E402


class WordCounter:
    """Small deterministic token counter for cross-phase parity fixtures."""

    identity = {"unit": "tokens", "name": "parity-word-counter", "version": "1"}

    def count(self, value: str) -> int:
        return len(value.split()) + 2


def _bundle_pair():
    text = (
        "# Bài học\n\n"
        "## Kiến thức\n\n"
        + "Nhiệt độ là −10 °C. Diện tích 12 m². Nội dung quan trọng. " * 25
    )
    options = {"source_id": "parity:rag-phases", "counter": WordCounter(), "max_tokens": 80}
    bundle = extracted_chunk_text(text, **options)
    return bundle, bundle, text


def test_extracted_phases_do_not_depend_on_prototype_package():
    phase_dirs = ("chunking", "embedding", "indexing", "search", "retrieval", "packing", "generation", "citations")
    offenders = []
    for phase in phase_dirs:
        for path in (REPOSITORY_ROOT / "services" / "rag" / phase).glob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "from idp" in text or "import idp" in text:
                offenders.append(str(path.relative_to(REPOSITORY_ROOT)))
    assert offenders == []


def test_all_extracted_phase_modules_import_without_prototype_path():
    modules = (
        "services.rag.embedding.text_embedding",
        "services.rag.embedding.bge_embedding",
        "services.rag.indexing.embedding_store",
        "services.rag.indexing.rag_corpus",
        "services.rag.search.retrieval_plan",
        "services.rag.search.retrieval_lexical",
        "services.rag.search.retrieval_fusion",
        "services.rag.search.retrieval_diversity",
        "services.rag.search.retrieval_probes",
        "services.rag.search.passage_rank",
        "services.rag.search.text_reranking",
        "services.rag.search.late_interaction",
        "services.rag.retrieval.retrieval",
        "services.rag.retrieval.corpus",
        "services.rag.retrieval.verified_rag",
        "services.rag.packing.retrieval_context",
        "services.rag.packing.passage_context",
        "services.rag.packing.neighbor_context",
        "services.rag.packing.semantic_packing",
        "services.rag.packing.continuation_context",
        "services.rag.packing.evidence_budget",
        "services.rag.generation.rag_generation",
        "services.rag.generation.rag_answer",
        "services.rag.generation.answer_contract",
        "services.rag.citations.source_quotes",
        "services.rag.citations.quote_alignment",
        "services.rag.citations.span_mapping",
        "services.rag.citations.claim_verification",
        "services.rag.citations.span_verification",
        "services.rag.pipeline",
    )
    for module in modules:
        importlib.import_module(module)


def test_phase_ownership_does_not_reintroduce_cross_phase_private_imports():
    """The extracted packages may compose public contracts, not private helpers."""
    forbidden = {
        "services/rag/citations/quote_alignment.py": (
            "from ..packing.", "from ..generation.",
        ),
        "services/rag/pipeline.py": ("from .retrieval.retrieval import AccessChangedError, RetrievalConfig, authorize\n",),
        "services/rag/retrieval/verified_rag.py": ("from .retrieval import AccessChangedError, authorize\n",),
    }
    for relative, needles in forbidden.items():
        text = (REPOSITORY_ROOT / relative).read_text(encoding="utf-8")
        assert not any(needle in text for needle in needles), relative


def test_search_primitives_match_prototype():
    pytest.importorskip(
        "idp.retrieval_plan",
        reason="the legacy RAG prototype is not included in the consolidated tree",
    )
    from idp.retrieval_plan import SearchRequest as OldRequest, anchors as old_anchors
    from idp.retrieval_plan import make_plan as old_make_plan, terms as old_terms, topic_terms as old_topic_terms
    from idp.retrieval_fusion import fuse_rankings as old_fuse
    from idp.retrieval_diversity import mmr_ids as old_mmr
    from idp.retrieval_lexical import FieldedBM25 as OldBM25
    from idp.retrieval_probes import probe_candidates as old_probe
    from services.rag.search.retrieval_diversity import mmr_ids as new_mmr
    from services.rag.search.retrieval_fusion import fuse_rankings as new_fuse
    from services.rag.search.retrieval_lexical import FieldedBM25 as NewBM25
    from services.rag.search.retrieval_plan import SearchRequest as NewRequest
    from services.rag.search.retrieval_plan import anchors as new_anchors
    from services.rag.search.retrieval_plan import make_plan as new_make_plan
    from services.rag.search.retrieval_plan import terms as new_terms, topic_terms as new_topic_terms
    from services.rag.search.retrieval_probes import probe_candidates as new_probe

    query = "So sánh diện tích hình tròn và hình vuông, nêu công thức."
    assert old_terms(query) == new_terms(query)
    assert old_anchors(query) == new_anchors(query)
    assert old_topic_terms(query) == new_topic_terms(query)
    old_plan = old_make_plan(OldRequest(query))
    new_plan = new_make_plan(NewRequest(query))
    # The runtime planner intentionally bumped its contract version when it
    # added conservative context-hint gating.  Compare the shared plan
    # semantics, but keep the version difference explicit rather than treating
    # a contract change as a parity failure.
    assert old_plan["version"] != new_plan["version"]
    assert {**old_plan, "version": new_plan["version"]} == new_plan

    old_bundle, new_bundle, _ = _bundle_pair()
    old_bm25 = OldBM25(old_bundle["children"], fold_accents=True)
    new_bm25 = NewBM25(new_bundle["children"], fold_accents=True)
    assert old_bm25.rank(query) == new_bm25.rank(query)
    assert old_bm25.matched_term_count(query) == new_bm25.matched_term_count(query)
    assert old_probe(query, old_bm25, limit=3, hits=3) == new_probe(query, new_bm25, limit=3, hits=3)

    arms = [
        ("dense", 0, [("a", 0.9), ("b", 0.8), ("c", 0.1)]),
        ("lexical", 0, [("b", 3.0), ("d", 2.0), ("a", 1.0)]),
    ]
    assert old_fuse(arms, method="rrf", rrf_constant=60, lexical_weight=1) == new_fuse(
        arms, method="rrf", rrf_constant=60, lexical_weight=1
    )
    vectors = np.array([[1.0, 0.0], [0.9, 0.1], [0.0, 1.0]], dtype=np.float32)
    vectors[1] /= np.linalg.norm(vectors[1])
    assert old_mmr(["a", "b", "c"], vectors, count=2, weight=0.7) == new_mmr(
        ["a", "b", "c"], vectors, count=2, weight=0.7
    )


def test_index_store_roundtrip_matches_prototype(tmp_path):
    pytest.importorskip(
        "idp.embedding_store",
        reason="the legacy RAG prototype is not included in the consolidated tree",
    )
    from idp.embedding_store import load_generation as old_load
    from idp.embedding_store import profile_id as old_profile, save_generation as old_save
    from services.rag.indexing.embedding_store import load_generation as new_load
    from services.rag.indexing.embedding_store import profile_id as new_profile, save_generation as new_save

    profile = {"adapter": "parity", "dimension": 2, "revision": "fixed"}
    rows = [
        {
            "chunk_id": "child-1",
            "source_id": "source-1",
            "chunk_export_id": "export-1",
            "source_sha256": "a" * 64,
            "embedding_input_sha256": "b" * 64,
            "input_tokens": 3,
        }
    ]
    vectors = np.array([[1.0, 0.0]], dtype=np.float32)
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    assert old_profile(profile) == new_profile(profile)
    old_manifest = old_save(old_dir, rows, vectors, profile)
    new_manifest = new_save(new_dir, rows, vectors, profile)
    assert old_manifest == new_manifest
    old_loaded = old_load(old_dir)
    new_loaded = new_load(new_dir)
    assert old_loaded[0] == new_loaded[0]
    assert np.array_equal(old_loaded[1], new_loaded[1])
    assert old_loaded[2:] == new_loaded[2:]


def test_packing_and_citations_match_prototype():
    pytest.importorskip(
        "idp.passage_context",
        reason="the legacy RAG prototype is not included in the consolidated tree",
    )
    from idp.passage_context import passage_context as old_passage
    from idp.quote_alignment import align_quotes as old_align_quotes
    from idp.rag_answer import answer_schema as old_answer_schema
    from idp.rag_answer import evidence_items as old_evidence_items
    from idp.rag_answer import messages_for as old_messages
    from idp.rag_answer import validate_answer as old_validate
    from idp.retrieval_context import expand_context as old_expand
    from idp.source_quotes import source_quote_enums as old_quote_enums
    from services.rag.citations.source_quotes import source_quote_enums as new_quote_enums
    from services.rag.citations.quote_alignment import align_quotes as new_align_quotes
    from services.rag.generation.rag_answer import answer_schema as new_answer_schema
    from services.rag.generation.rag_answer import evidence_items as new_evidence_items
    from services.rag.generation.rag_answer import messages_for as new_messages
    from services.rag.generation.rag_answer import validate_answer as new_validate
    from services.rag.packing.passage_context import passage_context as new_passage
    from services.rag.packing.retrieval_context import expand_context as new_expand

    old_bundle, new_bundle, _ = _bundle_pair()
    ids = [child["id"] for child in old_bundle["children"]]
    allowed = set(ids)
    context_args = {
        "ranked_child_ids": ids[:3],
        "allowed_child_ids": allowed,
        "counter": WordCounter(),
        "max_tokens": 600,
        "neighbor_radius": 1,
    }
    assert old_expand(old_bundle, **context_args) == new_expand(new_bundle, **context_args)

    passage_args = {
        "ranked_child_ids": ids,
        "query": "diện tích nhiệt độ",
        "allowed_child_ids": allowed,
        "counter": WordCounter(),
        "max_tokens": 600,
        "max_passages": 4,
        "paragraph_window": 1,
    }
    old_passages = old_passage(old_bundle, **passage_args)
    new_passages = new_passage(new_bundle, **passage_args)
    assert old_passages == new_passages

    old_evidence = old_evidence_items(old_passages[0])
    new_evidence = new_evidence_items(new_passages[0])
    assert old_evidence == new_evidence
    assert old_messages("Nêu diện tích.", old_evidence, policy="baseline") == new_messages(
        "Nêu diện tích.", new_evidence, policy="baseline"
    )
    assert old_answer_schema(old_evidence) == new_answer_schema(new_evidence)
    assert old_quote_enums(old_evidence) == new_quote_enums(new_evidence)

    raw = {
        "finish_reason": "stop",
        "text": json.dumps(
            {
                "status": "answered",
                "claims": [{"text": "Nội dung được tìm thấy.", "evidence": [{"id": "S1"}] }],
            },
            ensure_ascii=False,
        ),
    }
    assert old_validate(raw, old_evidence) == new_validate(raw, new_evidence)

    quote = "Nhiệt độ là −10 °C."
    quoted_raw = {
        "finish_reason": "stop",
        "text": json.dumps({
            "status": "answered",
            "claims": [{"text": "Nhiệt độ là −10 °C.",
                        "evidence": [{"id": "S1", "quote": quote}]}],
        }, ensure_ascii=False),
    }
    old_quoted = old_validate(quoted_raw, old_evidence, policy="focused_quotes")
    new_quoted = new_validate(quoted_raw, new_evidence, policy="focused_quotes")
    assert old_align_quotes(old_quoted, old_evidence) == new_align_quotes(new_quoted, new_evidence)


def test_protected_seeds_context_never_expands_or_hides_overflow():
    from services.rag.packing.retrieval_context import expand_context
    from services.rag.retrieval.retrieval import RetrievalConfig

    _, bundle, _ = _bundle_pair()
    ids = [child["id"] for child in bundle["children"]][:3]
    context = expand_context(
        bundle, ids, allowed_child_ids=set(ids), counter=WordCounter(),
        max_tokens=600, mode="protected_seeds", neighbor_radius=2,
    )
    assert context["mode"] == "protected_seeds"
    assert context["seed_child_ids"] == ids
    assert context["added_parent_child_ids"] == []
    assert context["added_neighbor_child_ids"] == []
    assert context["added_context_child_ids"] == []
    assert context["parent_attempts"] == []
    assert context["skipped_budget_child_ids"] == []
    assert {cid for item in context["items"] for cid in item["child_ids"]} == set(ids)
    assert RetrievalConfig(context_expansion="protected_seeds").context_expansion == "protected_seeds"

    overflow = expand_context(
        bundle, ids, allowed_child_ids=set(ids), counter=WordCounter(),
        max_tokens=8, mode="protected_seeds", neighbor_radius=2,
    )
    assert overflow["seed_child_ids"] == []
    assert overflow["items"] == []
    assert set(overflow["skipped_budget_child_ids"]) == set(ids)
    assert overflow["added_parent_child_ids"] == []
    assert overflow["added_neighbor_child_ids"] == []


def test_pipeline_composition_matches_prototype_with_fixed_retrieval_and_generation():
    pytest.importorskip(
        "idp.rag_pipeline",
        reason="the legacy RAG prototype is not included in the consolidated tree",
    )
    from idp.rag_pipeline import RagPipeline as OldPipeline
    from idp.retrieval_plan import SearchRequest as OldRequest
    from services.rag.pipeline import RagPipeline as NewPipeline
    from services.rag.search.retrieval_plan import SearchRequest as NewRequest

    class FakeRetriever:
        counter = WordCounter()
        identity = {"version": "fixed-retriever", "profile_id": "fixed"}

        def __init__(self):
            self.children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            allowed = authorize()
            item = {
                "id": "child-1",
                "source_id": "notes:v1",
                "section_path": ["Notes"],
                "text": "Alpha stores energy.",
                "source_spans": [{
                    "start": 0, "end": 20, "source_start": 100, "source_end": 120,
                }],
            }
            return {
                "context": {"items": [item] if "child-1" in allowed else []},
                "trace": {"fixed": True},
            }

    class FakeGenerator:
        counter = WordCounter()
        identity = {"model": "fixed-generator"}
        context_tokens = 4096
        max_new_tokens = 128

        def count_messages(self, messages):
            return self.counter.count(json.dumps(messages, ensure_ascii=False))

        def generate(self, messages, schema):
            payload = json.loads(messages[1]["content"])
            evidence = payload["evidence"][0]
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "status": "answered",
                    "claims": [{"text": evidence["text"], "evidence": [{"id": evidence["id"]}]}],
                }, ensure_ascii=False),
            }

    old_result = OldPipeline(FakeRetriever(), generator=FakeGenerator()).answer(
        OldRequest("Where is the stored energy?"), authorize=lambda: {"child-1"}
    )
    new_result = NewPipeline(FakeRetriever(), generator=FakeGenerator()).answer(
        NewRequest("Where is the stored energy?"), authorize=lambda: {"child-1"}
    )
    for key in ("status", "version", "answer_version", "claims", "answer", "evidence", "retrieval"):
        assert new_result[key] == old_result[key]
    # The extracted pipeline uses the shorter one-claim direct-answer contract
    # for a direct lookup, while the prototype keeps its baseline prompt.
    # Retrieval/evidence parity is asserted above; prompt token counts need not
    # match across distinct answer contracts.
    assert new_result["trace"]["prompt_tokens"] > 0
    assert new_result["trace"]["dropped_evidence_ids"] == old_result["trace"]["dropped_evidence_ids"]


def test_pipeline_rejects_embedding_tokenizer_for_generation_context():
    """Context budgets must use the generator tokenizer, never BGE by accident."""
    from services.rag.pipeline import RagPipeline

    class GeneratorCounter(WordCounter):
        identity = {"unit": "tokens", "name": "generator-counter", "version": "1"}

    class FakeRetriever:
        counter = WordCounter()
        identity = {"version": "fixed-retriever", "profile_id": "fixed"}

    class FakeGenerator:
        counter = GeneratorCounter()
        identity = {"model": "fixed-generator"}

    with pytest.raises(ValueError, match="generator tokenizer"):
        RagPipeline(FakeRetriever(), generator=FakeGenerator())


def test_real_corpus_build_load_and_retrieval_match_prototype(tmp_path):
    """Exercise immutable artifacts and query serving, not only fake components."""
    pytest.importorskip(
        "idp.rag_corpus",
        reason="the legacy RAG prototype is not included in the consolidated tree",
    )
    from idp.rag_corpus import TextDocument as OldDocument
    from idp.rag_corpus import build_corpus as old_build
    from idp.rag_corpus import load_corpus as old_load
    from idp.retrieval_plan import SearchRequest as OldRequest
    from services.rag.indexing.rag_corpus import TextDocument as NewDocument
    from services.rag.indexing.rag_corpus import build_corpus as new_build
    from services.rag.indexing.rag_corpus import load_corpus as new_compat_load
    from services.rag.retrieval.corpus import load_retriever
    from services.rag.search.retrieval_plan import SearchRequest as NewRequest

    class CorpusEncoder:
        counter = WordCounter()

        def __init__(self):
            self.identity = {"model": "parity-corpus-encoder", "dimension": 8,
                             "passage_prefix": "", "query_prefix": ""}

        def encode(self, texts, *, role, batch_size=1, progress=None):
            rows = []
            for text in texts:
                folded = text.casefold()
                value = np.array([
                    "alpha" in folded, "beta" in folded, "gamma" in folded,
                    "energy" in folded, "nhiệt" in folded, "diện" in folded,
                    "area" in folded, "question" in folded,
                ], dtype=np.float32)
                if not value.any():
                    value[0] = 1.0
                value /= np.linalg.norm(value)
                rows.append(value)
            return np.stack(rows).astype(np.float32), {"role": role, "count": len(rows)}

    documents = [
        {"source_id": "parity:notes", "text": "# Notes\n\nAlpha stores energy.\n\n## Area\n\nDiện tích là area."},
        {"source_id": "parity:lab", "text": "# Lab\n\nGamma is measured in the experiment."},
    ]
    old_documents = [OldDocument(**item) for item in documents]
    new_documents = [NewDocument(**item) for item in documents]
    old_dir, new_dir = tmp_path / "old-corpus", tmp_path / "new-corpus"
    old_encoder, new_encoder = CorpusEncoder(), CorpusEncoder()
    old_build(old_documents, old_dir, encoder=old_encoder, max_tokens=80)
    new_build(new_documents, new_dir, encoder=new_encoder, max_tokens=80)
    old_retriever, old_sources, old_manifest = old_load(old_dir, encoder=old_encoder)
    new_retriever, new_sources, new_manifest = load_retriever(new_dir, encoder=new_encoder)
    compat_retriever, compat_sources, compat_manifest = new_compat_load(new_dir, encoder=new_encoder)
    assert old_sources == new_sources == {item["source_id"]: item["text"] for item in documents}
    assert old_manifest["profile_id"] == new_manifest["profile_id"]
    assert compat_sources == new_sources and compat_manifest["profile_id"] == new_manifest["profile_id"]
    assert compat_retriever.row_ids == new_retriever.row_ids

    query = "Where is the stored energy?"
    allowed = lambda: set(old_retriever.children)
    old_result = old_retriever.retrieve(OldRequest(query), authorize=allowed)
    new_result = new_retriever.retrieve(NewRequest(query), authorize=lambda: set(new_retriever.children))
    assert new_result["status"] == old_result["status"]
    assert new_result["ranked_child_ids"] == old_result["ranked_child_ids"]
    assert new_result["context"] == old_result["context"]
    assert new_result["flags"] == old_result["flags"]
