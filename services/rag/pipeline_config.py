"""Pipeline version constants, policy routing helpers, and retrieval config profiles."""
from __future__ import annotations

from dataclasses import replace

from .generation.extractive_reader import (
    EXTRACTIVE_ANSWER_VERSION,
    EXTRACTIVE_FALLBACK_ANSWER_VERSION,
    extractive_answer_schema,
    extractive_messages_for,
    validate_extractive_answer,
)
from .generation.rag_answer import (
    REASONED_SYNTHESIS_ANSWER_VERSION,
    answer_schema,
    answer_version,
    messages_for,
    reasoned_synthesis_messages_for,
    validate_answer,
)
from .generation.vi_mrc_reader import VI_MRC_ANSWER_VERSION
from .retrieval.retrieval import RetrievalConfig

RAG_VERSION = "idp-text-rag-3"
EDUCATION_BASELINE_VERSION = "idp-education-baseline-1"
VIETNAMESE_EDUCATION_VERSION = "idp-vietnamese-education-2"
FOCUSED_RAG_VERSION = "idp-text-rag-focused-quotes-1"
QUESTION_FOCUSED_RAG_VERSION = "idp-text-rag-question-focused-1"
DIRECT_ANSWER_RAG_VERSION = "idp-text-rag-direct-answer-1"
ADAPTIVE_ANSWER_RAG_VERSION = "idp-text-rag-adaptive-answer-2"
STEP_BY_STEP_RAG_VERSION = "idp-text-rag-step-by-step-1"
EDU_TUTOR_RAG_VERSION = "idp-text-rag-edu-tutor-1"
EXTRACTIVE_RAG_VERSION = "idp-text-rag-extractive-1"
EXTRACTIVE_FALLBACK_RAG_VERSION = "idp-text-rag-extractive-fallback-1"
SOURCE_QUOTES_RAG_VERSION = "idp-text-rag-source-quotes-1"
ALIGNED_SOURCE_QUOTES_RAG_VERSION = "idp-text-rag-source-quotes-aligned-1"
VI_MRC_RAG_VERSION = "idp-vi-mrc-large-rag-10"
MRC_QUERY_RESOLUTION_VERSION = "idp-rag-mrc-query-resolution-2"
QUERY_UNDERSTANDING_VERSION = "idp-rag-query-understanding-2"
SYNTHESIS_ROUTE_VERSION = "idp-rag-structured-synthesis-route-20"
MULTIHOP_FOLLOW_UP_ROUNDS = 3


def _rag_version(policy, citation_alignment):
    if citation_alignment != "none":
        return ALIGNED_SOURCE_QUOTES_RAG_VERSION
    return {"baseline": RAG_VERSION, "question_focused": QUESTION_FOCUSED_RAG_VERSION,
            "direct_answer": DIRECT_ANSWER_RAG_VERSION, "adaptive_answer": ADAPTIVE_ANSWER_RAG_VERSION,
            "step_by_step": STEP_BY_STEP_RAG_VERSION,
            "edu_tutor": EDU_TUTOR_RAG_VERSION,
            "extractive": EXTRACTIVE_RAG_VERSION,
            "extractive_fallback": EXTRACTIVE_FALLBACK_RAG_VERSION,
            "focused_quotes": FOCUSED_RAG_VERSION, "source_quotes": SOURCE_QUOTES_RAG_VERSION,
            "vi_mrc": VI_MRC_RAG_VERSION}[policy]


def _answer_version(policy):
    if policy == "extractive_fallback":
        return EXTRACTIVE_FALLBACK_ANSWER_VERSION
    if policy == "vi_mrc":
        return VI_MRC_ANSWER_VERSION
    return EXTRACTIVE_ANSWER_VERSION if policy == "extractive" else answer_version(policy)


def _messages_for_policy(query, evidence, context_hint, policy, *, recent_turns=()):
    if policy in {"extractive", "extractive_fallback"}:
        return extractive_messages_for(query, evidence, context_hint)
    if policy == "reasoned_synthesis":
        return reasoned_synthesis_messages_for(query, evidence, context_hint, recent_turns=recent_turns)
    if policy == "vi_mrc":
        # The reader itself does not consume chat messages, but the packer still
        # needs a deterministic prompt-shaped representation for token budgeting.
        return messages_for(query, evidence, context_hint, policy="direct_answer", recent_turns=recent_turns)
    return messages_for(query, evidence, context_hint, policy=policy, recent_turns=recent_turns)


def _answer_schema_for_policy(evidence, policy):
    return (extractive_answer_schema(evidence) if policy in {"extractive", "extractive_fallback"}
            else answer_schema(evidence, policy="direct_answer") if policy == "vi_mrc"
            else answer_schema(evidence, policy=policy))


def _validate_answer_for_policy(raw, evidence, policy):
    if policy in {"extractive", "extractive_fallback"}:
        return validate_extractive_answer(raw, evidence)[0]
    if policy == "vi_mrc":
        raise ValueError("vi_mrc_answer_is_reader_owned")
    return validate_answer(raw, evidence, policy=policy)


def _validate_citation_alignment(answer_policy, citation_alignment):
    if citation_alignment not in ("none", "bm25"):
        raise ValueError("invalid_citation_alignment")
    if citation_alignment == "bm25" and answer_policy != "source_quotes":
        raise ValueError("quote_alignment_requires_source_quotes")


def baseline_config():
    return RetrievalConfig(arms=("dense", "lexical"), decompose_comparisons=False,
        balance_facets=False, enable_recovery=False, neighbor_radius=0, linked_unit_limit=0)


def education_baseline_config():
    """Router-free hybrid baseline; metadata expansion never evicts reserved hits."""
    return replace(baseline_config(), context_expansion="parent_then_neighbors", neighbor_radius=1)


def vietnamese_education_config():
    """Explicit corpus-language policy, retaining baseline RRF and all source text.

    Does not classify a question's subject or restore guessed accents. Enable
    for Vietnamese educational corpora; folding remains ambiguous at collisions.
    Multi-hop prompt ordering is handled at the merge boundary; keep this
    retrieval budget conservative so direct and structured routes do not pay
    for an unnecessarily large candidate context.
    """
    return replace(
        education_baseline_config(),
        accent_fallback=True,
        context_tokens=2560,
        # Accentless queries need a query-focused packing pass because the
        # folded lexical arm can place the answer-bearing child just outside
        # the compact seed set.  Keep the existing chunk path for accented
        # queries: passage packing is gated on an actually applied accent
        # fallback, so direct and structured queries do not pay this cost by
        # default and their evidence ordering remains unchanged.
        context_selection="passages",
        passage_pool="fused",
        passage_strategy="rank_lexical",
        passage_bigrams=True,
        passage_gate="accent_fallback",
    )


def educational_structured_config():
    """Opt-in Phase 1 Edu Document QA profile: hybrid + anchor/section arms + global overview."""
    return replace(
        vietnamese_education_config(),
        arms=("dense", "lexical", "structure", "section"),
        enable_global_summary=True,
    )


def vi_mrc_config(*, seed_limit=12):
    """Retrieval profile used by the adapted Vietnamese MRC benchmark path."""
    # MRC has a cheap one-passage fast pass, so keep a wider authorized
    # candidate pool for its bounded retry/tail path.  The larger pool does
    # not force a larger generator prompt or a full reader forward pass.
    if type(seed_limit) is not int or not 8 <= seed_limit <= 20:
        raise ValueError("invalid vi-mrc seed_limit")
    return replace(
        vietnamese_education_config(),
        # Reserve room for a few sibling chunks from the same authorized
        # source. Multi-turn questions often hit the correct article but a
        # neighboring chunk; bounded linked expansion improves answer recall.
        # Keep the configured primary seeds so source-level recall is not traded
        # away for the sibling expansion.
        seed_limit=seed_limit,
        linked_unit_limit=4,
        context_tokens=3072,
    )

