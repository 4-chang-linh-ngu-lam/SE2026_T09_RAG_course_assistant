"""Composition of the extracted RAG stages for offline/local text evaluation.

This module owns orchestration only. It does not create a service endpoint,
perform authorization itself, or replace the Core/Document permission checks.
"""
from __future__ import annotations

import copy
import json
import re
import time
import unicodedata
from dataclasses import replace

from .generation.rag_answer import (
    REASONED_SYNTHESIS_ANSWER_VERSION, answer_version, answer_schema, attach_visual_evidence,
    evidence_items, messages_for, reasoned_synthesis_messages_for, reasoned_synthesis_schema,
    validate_answer, validate_reasoned_synthesis, is_boolean_query,
)
from .generation.math_tool import needs_math_tool, plan_and_compute_math
from .generation.extractive_reader import (
    EXTRACTIVE_ANSWER_VERSION,
    EXTRACTIVE_FALLBACK_ANSWER_VERSION,
    EXTRACTIVE_FALLBACK_ERRORS,
    extractive_answer_schema,
    extractive_messages_for,
    validate_extractive_answer,
)
from .generation.vi_mrc_reader import (
    VI_MRC_ANSWER_VERSION,
    answer_from_result,
)
from .generation.reasoning_ops import (
    REASONING_OPERATOR_VERSION,
    is_explicit_age_comparison,
    localize_boolean_answer,
    solve_explicit_age_comparison,
    solve_explicit_alias_list,
    solve_bilingual_award_alias,
    solve_source_bound_multifact,
)
from .retrieval.corpus import load_retriever
from .retrieval.retrieval import AccessChangedError, RetrievalConfig, authorize as validate_authorization
from .retrieval.mrc_recovery import LexicalDateRecovery, relative_event_candidate
from .retrieval.multihop import (
    MultiHopDecision, has_explicit_composition_target, should_plan, should_synthesize,
)
from .retrieval.conversation_state import (
    ConversationAwareMultiHopPlanner,
    ConversationStateManager,
    ConversationStateQueryWriter,
)
from .search.retrieval_plan import SearchRequest, is_simple_conversation_query, should_use_context_hint
from .citations.source_quotes import SourceBoundSchemaError
from .citations.quote_alignment import ALIGNMENT_VERSION, align_quotes
from .packing.evidence_budget import fit_evidence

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


_PROMPT_OVERLAP_STOPWORDS = {
    "bao", "nhieu", "nhung", "nao", "nào", "cai", "cái", "gi", "gì", "la", "là",
    "the", "thế", "sao", "khi", "where", "what", "which", "when", "how", "does",
    "did", "are", "is", "and", "or", "va", "và", "co", "có", "duoc", "được",
}


def _folded_query_terms(text):
    """Return compact accent-folded terms for local prompt ordering only."""
    if not isinstance(text, str):
        return set()
    folded = "".join(
        char for char in unicodedata.normalize("NFD", text.casefold())
        if unicodedata.category(char) != "Mn"
    ).replace("đ", "d")
    return {
        token for token in re.findall(r"\w+", folded, flags=re.UNICODE)
        if len(token) >= 3 and token not in _PROMPT_OVERLAP_STOPWORDS
    }


def _merge_multihop_retrieval(results, *, counter, decision):
    """Merge child/context records returned by bounded subquery retrievals."""
    if not results:
        raise ValueError("multi-hop retrieval requires at least one result")
    if len(results) == 1:
        return results[0]
    merged_items, seen_items, seen_payloads = [], set(), set()
    ranked_ids, seen_ids = [], set()
    max_rank = max(len(result.get("ranked_child_ids", ())) for result in results)
    for rank in range(max_rank):
        for result in results:
            ranked = result.get("ranked_child_ids", ())
            if rank < len(ranked) and ranked[rank] not in seen_ids:
                seen_ids.add(ranked[rank])
                ranked_ids.append(ranked[rank])
    # Interleave per-query context instead of placing the entire original
    # retrieval before every subquery.  The evidence fitter drops whole records
    # from the tail under a tight generator budget; round-robin ordering keeps
    # the highest-ranked item from each independent facet visible before that
    # cutoff, while preserving each retriever's local rank order.
    # Context expansion may compact a high-ranked child with a neighbour or a
    # parent.  Re-rank each arm's materialized records by a tiny lexical
    # overlap with that arm's own query before interleaving.  This keeps the
    # answer-bearing record for every independent facet near the front of the
    # final prompt; it does not create candidates or alter retrieval scores.
    arm_queries = ("",) + tuple(decision.queries)
    context_items = []
    for index, result in enumerate(results):
        items = list(result.get("context", {}).get("items", ()))
        query = arm_queries[index] if index < len(arm_queries) else ""
        if query:
            query_terms = _folded_query_terms(query)
            scored = []
            for item_index, item in enumerate(items):
                text = item.get("text", "") if isinstance(item, dict) else ""
                overlap = len(query_terms & _folded_query_terms(text))
                scored.append((-overlap, item_index, item))
            scored.sort(key=lambda row: (row[0], row[1]))
            items = [row[2] for row in scored]
        context_items.append(items)
    max_context_rank = max((len(items) for items in context_items), default=0)
    for rank in range(max_context_rank):
        for items in context_items:
            if rank >= len(items):
                continue
            item = items[rank]
            item_id = item.get("id")
            # Different query arms can materialize the same source window with
            # a different synthetic ID.  Keeping identical source text twice
            # wastes the final prompt budget and can evict a later facet.
            payload_key = " ".join(str(item.get("text", "")).split())
            if item_id not in seen_items and payload_key not in seen_payloads:
                seen_items.add(item_id)
                seen_payloads.add(payload_key)
                merged_items.append(copy.deepcopy(item))
    context_text = "\n\n".join(f"[{item['id']}]\n{item['text']}" for item in merged_items)
    first = copy.deepcopy(results[0])
    first["status"] = "retrieved_unverified" if merged_items else "no_context"
    first["ranked_child_ids"] = ranked_ids
    first["context"] = {
        **first.get("context", {}),
        "context": context_text,
        "items": merged_items,
        "seed_child_ids": list(dict.fromkeys(
            seed for result in results
            for seed in result.get("context", {}).get("seed_child_ids", ())
        )),
        "budget_count": counter.count(context_text),
        "skipped_budget_child_ids": list(dict.fromkeys(
            skipped for result in results
            for skipped in result.get("context", {}).get("skipped_budget_child_ids", ())
        )),
    }
    traces = [result.get("trace", {}) for result in results]
    flags = list(dict.fromkeys(flag for result in results for flag in result.get("flags", ())))
    first["flags"] = flags
    first["trace"] = {
        **first.get("trace", {}),
        "total_ms": sum(trace.get("total_ms", 0.0) for trace in traces),
        "query_embeddings_computed": sum(trace.get("query_embeddings_computed", 0) for trace in traces),
        "passes": [stage for trace in traces for stage in trace.get("passes", ())],
        "multi_hop": {"status": "applied", "mode": decision.mode,
                      "queries": list(decision.queries), "hops": len(results),
                      "requires_synthesis": decision.requires_synthesis},
    }
    return first


def _compact_multihop_context(context, *, counter, decision, queries=None, max_items_per_query=4):
    """Keep a bounded, query-relevant slice of merged multi-hop context.

    Each retrieval arm already passed authorization and ranking.  Structured
    synthesis rarely needs every neighbour from every arm, but tail-first
    prompt fitting can otherwise remove the last independent facet.  Select a
    small overlap-ranked slice per arm, then preserve original order.  This is
    a generic packing optimization: it uses only the executed subqueries and
    evidence text, never benchmark answers or source-specific rules.
    """
    if not isinstance(context, dict) or not decision.requires_synthesis:
        return context
    queries = tuple(decision.queries if queries is None else queries)
    items = list(context.get("items", ()))
    if len(items) <= max_items_per_query * (len(queries) + 1):
        return context
    if type(max_items_per_query) is not int or max_items_per_query < 1:
        raise ValueError("invalid multi-hop context slice")
    selected = set(range(min(max_items_per_query, len(items))))
    for query in queries:
        terms = _folded_query_terms(query)
        ranked = []
        for index, item in enumerate(items):
            text = item.get("text", "") if isinstance(item, dict) else ""
            ranked.append((-len(terms & _folded_query_terms(text)), index))
        ranked.sort()
        selected.update(index for _, index in ranked[:max_items_per_query])
    selected_items = [items[index] for index in sorted(selected)]
    rendered = "\n\n".join(
        f"[{item['id']}]\n{item['text']}" for item in selected_items
    )
    compacted = copy.deepcopy(context)
    compacted.update({
        "items": selected_items,
        "context": rendered,
        "budget_count": counter.count(rendered),
        "multi_hop_compaction": {
            "status": "applied",
            "before_items": len(items),
            "after_items": len(selected_items),
            "max_items_per_query": max_items_per_query,
        },
    })
    return compacted


def _authorized_mrc_tail(evidence, retrieved, retriever, authorized_child_ids, *, limit):
    """Append a bounded tail of already-ranked authorized children.

    The normal context pack is intentionally small.  A reader or fallback
    generator can still abstain when the answer is ranked just outside that
    pack, so this helper exposes only the next few children from the same retrieval result.
    It never searches the corpus, widens scope, or trusts source IDs from the
    conversation state.  The caller must perform a fresh authorization check
    before and after using the returned records.
    """
    if not isinstance(evidence, list) or not isinstance(retrieved, dict):
        raise ValueError("invalid MRC tail inputs")
    if type(limit) is not int or limit < len(evidence):
        raise ValueError("invalid MRC tail limit")
    ranked = retrieved.get("ranked_child_ids", ())
    if not isinstance(ranked, (list, tuple)):
        return list(evidence)
    authorized = set(authorized_child_ids)
    existing_child_ids = {
        item.get("record", {}).get("id")
        for item in evidence if isinstance(item, dict)
        and isinstance(item.get("record"), dict)
    }
    result = list(evidence)
    for child_id in ranked:
        if len(result) >= limit or child_id in existing_child_ids or child_id not in authorized:
            continue
        child = retriever.children.get(child_id)
        if not isinstance(child, dict) or not child.get("retrieval_eligible", True):
            continue
        text = child.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        result.append({
            "id": f"S{len(result) + 1}",
            "text": text,
            "title": " > ".join(child.get("section_path", ())),
            "record": copy.deepcopy(child),
        })
        existing_child_ids.add(child_id)
    return result


def _mrc_tail_answer_is_confident(reader_result, answer, reader):
    if answer.get("status") != "answered":
        return False
    candidate = reader_result.get("candidate")
    margin = candidate.get("null_margin") if isinstance(candidate, dict) else None
    floor = getattr(reader, "retry_margin_threshold", 5.0)
    return isinstance(margin, (int, float)) and margin >= floor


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


class RagPipeline:
    def __init__(self, retriever, *, generator, answer_policy="baseline", citation_alignment="none",
                 verifier=None, on_verifier_error="keep", mrc_reader=None, mrc_recovery=None,
                 multihop_planner=None, mrc_generator_fallback=False, conversation_query_rewriter=None,
                 enable_visual_evidence=False, max_visual_evidence=2, enable_math_tool=False,
                 selective_thinking=False, thinking_max_tokens=4096):
        if retriever.counter.identity != generator.counter.identity:
            raise ValueError("retrieval context must use the generator tokenizer")
        _answer_version(answer_policy)  # validates the selected offline answer contract
        _validate_citation_alignment(answer_policy, citation_alignment)
        if answer_policy == "vi_mrc" and not (
            callable(getattr(mrc_reader, "answer", None))
            or callable(getattr(mrc_reader, "answer_adaptive", None))
        ):
            raise ValueError("vi_mrc_reader_required")
        if mrc_reader is not None and not isinstance(getattr(mrc_reader, "identity", None), dict):
            raise ValueError("invalid_vi_mrc_reader")
        if mrc_reader is not None and answer_policy != "vi_mrc":
            raise ValueError("vi_mrc_reader_requires_vi_mrc_policy")
        if answer_policy == "vi_mrc" and mrc_recovery is None and hasattr(retriever, "sources"):
            mrc_recovery = LexicalDateRecovery(retriever.sources)
        if mrc_recovery is False:
            mrc_recovery = None
        if mrc_recovery is not None and (
            not callable(getattr(mrc_recovery, "rank_sources", None))
            or not callable(getattr(mrc_recovery, "evidence", None))
            or not isinstance(getattr(mrc_recovery, "identity", None), dict)
        ):
            raise ValueError("invalid_vi_mrc_recovery")
        if mrc_recovery is not None and answer_policy != "vi_mrc":
            raise ValueError("vi_mrc_recovery_requires_vi_mrc_policy")
        if verifier is not None and not callable(getattr(verifier, "verify", None)):
            raise ValueError("invalid_claim_verifier")
        if on_verifier_error not in ("keep", "refuse"):
            raise ValueError("invalid_on_verifier_error")
        if type(mrc_generator_fallback) is not bool:
            raise ValueError("invalid_mrc_generator_fallback")
        if mrc_generator_fallback and answer_policy != "vi_mrc":
            raise ValueError("mrc_generator_fallback_requires_vi_mrc_policy")
        if multihop_planner is not None and not callable(getattr(multihop_planner, "plan", None)):
            raise ValueError("invalid_multihop_planner")
        if multihop_planner is not None and not isinstance(getattr(multihop_planner, "identity", None), dict):
            raise ValueError("invalid_multihop_planner_identity")
        if conversation_query_rewriter is not None and not callable(conversation_query_rewriter):
            raise ValueError("invalid_conversation_query_rewriter")
        if conversation_query_rewriter is not None and not isinstance(
            getattr(conversation_query_rewriter, "identity", None), dict
        ):
            raise ValueError("invalid_conversation_query_rewriter_identity")
        if type(enable_visual_evidence) is not bool:
            raise ValueError("invalid_enable_visual_evidence")
        if type(max_visual_evidence) is not int or not 1 <= max_visual_evidence <= 4:
            raise ValueError("invalid_max_visual_evidence")
        if type(enable_math_tool) is not bool:
            raise ValueError("invalid_enable_math_tool")
        if type(selective_thinking) is not bool:
            raise ValueError("invalid_selective_thinking")
        if type(thinking_max_tokens) is not int or not 512 <= thinking_max_tokens <= 16384:
            raise ValueError("invalid_thinking_max_tokens")
        self.retriever, self.generator = retriever, generator
        self.multihop_planner = multihop_planner
        self._conversation_query_rewriter = conversation_query_rewriter
        self.mrc_reader, self.mrc_recovery = mrc_reader, mrc_recovery
        self._mrc_generator_fallback = mrc_generator_fallback
        self._verifier = verifier
        self._on_verifier_error = on_verifier_error
        self._answer_policy_binding = answer_policy
        self._citation_alignment_binding = citation_alignment
        self._enable_visual_evidence = enable_visual_evidence
        self._max_visual_evidence = max_visual_evidence
        self._enable_math_tool = enable_math_tool
        self._selective_thinking = selective_thinking
        self._thinking_max_tokens = thinking_max_tokens
        version = _rag_version(answer_policy, citation_alignment)
        self.identity = {"version": version, "answer_version": _answer_version(answer_policy),
                         "answer_policy": answer_policy,
                         "structured_synthesis_version": REASONED_SYNTHESIS_ANSWER_VERSION,
                         "synthesis_route_version": SYNTHESIS_ROUTE_VERSION,
                         "mrc_query_resolution_version": MRC_QUERY_RESOLUTION_VERSION,
                         "query_understanding_version": QUERY_UNDERSTANDING_VERSION,
                         "multihop_follow_up_rounds": MULTIHOP_FOLLOW_UP_ROUNDS,
                         "reasoning_operator_version": REASONING_OPERATOR_VERSION,
                         "citation_alignment": citation_alignment,
                         "quote_alignment_version": ALIGNMENT_VERSION if citation_alignment == "bm25" else None,
                         "verifier": copy.deepcopy(getattr(verifier, "identity", None)) if verifier is not None else None,
                         "on_verifier_error": on_verifier_error if verifier is not None else None,
                         "mrc_generator_fallback": mrc_generator_fallback,
                         "retrieval": copy.deepcopy(retriever.identity),
                         "generator": copy.deepcopy(generator.identity),
                         "multihop_planner": copy.deepcopy(getattr(multihop_planner, "identity", None)),
                         "conversation_query_rewriter": copy.deepcopy(
                             getattr(conversation_query_rewriter, "identity", None)
                         ),
                         "mrc_reader": copy.deepcopy(getattr(mrc_reader, "identity", None)),
                         "mrc_recovery": copy.deepcopy(getattr(mrc_recovery, "identity", None))}

    @property
    def answer_policy(self):
        return self._answer_policy_binding

    def _generate(self, messages, schema, *, thinking: bool = False):
        if thinking and self._selective_thinking:
            import inspect
            try:
                sig = inspect.signature(self.generator.generate)
                params = sig.parameters
                has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                kwargs = {}
                if has_varkw or "enable_thinking" in params:
                    kwargs["enable_thinking"] = True
                if has_varkw or "max_tokens" in params:
                    kwargs["max_tokens"] = self._thinking_max_tokens
                if kwargs:
                    return self.generator.generate(messages, schema, **kwargs)
            except (TypeError, ValueError):
                pass
        return self.generator.generate(messages, schema)

    @classmethod
    def from_corpus(cls, directory, *, encoder, generator, config=None, reranker=None,
                    answer_policy="baseline", citation_alignment="none", verifier=None,
                    on_verifier_error="keep", mrc_reader=None, mrc_recovery=None,
                    multihop_planner=None, mrc_generator_fallback=False, conversation_query_rewriter=None):
        _answer_version(answer_policy)
        _validate_citation_alignment(answer_policy, citation_alignment)
        retriever, _, _ = load_retriever(directory, encoder=encoder, context_counter=generator.counter,
            config=baseline_config() if config is None else config, reranker=reranker)
        return cls(retriever, generator=generator, answer_policy=answer_policy,
                   citation_alignment=citation_alignment, verifier=verifier,
                   on_verifier_error=on_verifier_error, mrc_reader=mrc_reader,
                   mrc_recovery=mrc_recovery, multihop_planner=multihop_planner,
                   mrc_generator_fallback=mrc_generator_fallback,
                   conversation_query_rewriter=conversation_query_rewriter)

    def _answer_simple_conversation(self, request, started):
        messages = [
            {"role": "system", "content": (
                "Answer the user's short casual message in Vietnamese, naturally and concisely. "
                "This is ordinary conversation, not document question answering. "
                "Do not invent sources, citations, document facts, or a long explanation. "
                "Return JSON with exactly one response string. /no_think"
            )},
            {"role": "user", "content": request.query},
        ]
        schema = {
            "type": "object", "additionalProperties": False,
            "required": ["response"],
            "properties": {"response": {"type": "string", "minLength": 1, "maxLength": 1000}},
        }
        raw, failure, text = {}, None, ""
        try:
            raw = self.generator.generate(messages, schema)
            if raw.get("finish_reason") != "stop":
                raise ValueError("generation_not_complete")
            payload = json.loads(raw.get("text", ""))
            text = payload["response"].strip()
            if not text:
                raise ValueError("empty_conversation_response")
            status = "answered"
        except Exception as error:
            failure = type(error).__name__
            status = "generation_failed"
        result = {
            "version": "idp-rag-conversation-1", "answer_version": "idp-rag-conversation-1",
            "status": status, "answer": text, "claims": [],
            "retrieval": {"status": "not_applicable", "ranked_child_ids": [],
                          "context": {"items": []}, "flags": [], "trace": {"passes": []}},
            "evidence": [], "citation_location_verified": True,
            "semantic_grounding_verified": False, "identity": copy.deepcopy(self.identity),
            "trace": {
                "total_seconds": time.perf_counter() - started,
                "generation_seconds": time.perf_counter() - started,
                "prompt_tokens": raw.get("usage", {}).get("prompt_tokens", 0),
                "generation_failure": failure,
                "raw_generation_text": raw.get("text"),
                "usage": raw.get("usage", {}),
                "answer_policy": "conversation",
                "answer_strategy": "generator:conversation",
                "effective_answer_version": "idp-rag-conversation-1",
                "query_understanding": {
                    "version": QUERY_UNDERSTANDING_VERSION,
                    "original_query": request.query, "resolved_query": request.query,
                    "changed": False, "source": "original", "retrieval_queries": [],
                },
            },
            "grants_authorization": False, "certifies_answer_correctness": False,
        }
        return result

    def answer(self, request: SearchRequest, *, authorize,
               conversation_state: ConversationStateManager | None = None):
        started = time.perf_counter()
        if (self.identity.get("answer_policy") != self._answer_policy_binding
                or self.identity.get("answer_version") != _answer_version(self._answer_policy_binding)
                or self.identity.get("citation_alignment") != self._citation_alignment_binding
                or self.identity.get("quote_alignment_version") != (
                    ALIGNMENT_VERSION if self._citation_alignment_binding == "bm25" else None)
                or self.identity.get("version") != _rag_version(
                    self._answer_policy_binding, self._citation_alignment_binding)
                or self.identity.get("structured_synthesis_version")
                != REASONED_SYNTHESIS_ANSWER_VERSION
                or self.identity.get("synthesis_route_version") != SYNTHESIS_ROUTE_VERSION
                or self.identity.get("query_understanding_version") != QUERY_UNDERSTANDING_VERSION
                or self.identity.get("multihop_follow_up_rounds") != MULTIHOP_FOLLOW_UP_ROUNDS
                or self.identity.get("reasoning_operator_version") != REASONING_OPERATOR_VERSION
                or self.identity.get("mrc_generator_fallback") != self._mrc_generator_fallback
                or self.identity.get("conversation_query_rewriter") != getattr(
                    self._conversation_query_rewriter, "identity", None)
                or self.generator.identity != self.identity["generator"]
                or getattr(self.multihop_planner, "identity", None) != self.identity["multihop_planner"]
                or getattr(self.mrc_reader, "identity", None) != self.identity["mrc_reader"]
                or getattr(self.mrc_recovery, "identity", None) != self.identity["mrc_recovery"]
                or self.retriever.identity != self.identity["retrieval"]
                or self.retriever.counter.identity != self.generator.counter.identity):
            raise ValueError("RAG component identity changed after binding")
        if conversation_state is not None and not isinstance(
            conversation_state, ConversationStateManager
        ):
            raise ValueError("conversation_state must be ConversationStateManager")
        if is_simple_conversation_query(request.query):
            result = self._answer_simple_conversation(request, started)
            if conversation_state is not None:
                conversation_state.record_result(request, result)
                result["trace"]["conversation_state"] = {
                    "status": "updated", "invalidated_previous_state": False,
                    "identity": copy.deepcopy(conversation_state.identity),
                    "turn_count": conversation_state.snapshot().turn_count,
                }
            return result
        planner = self.multihop_planner
        known = set(self.retriever.children)
        initial = validate_authorization(authorize, known)
        conversation_state_valid = None
        conversation_resolved_query = None
        conversation_resolution_trace = None
        active_recent_turns = ()
        if conversation_state is not None:
            authorized_sources = {
                self.retriever.children[child_id].get("source_id")
                for child_id in initial
                if self.retriever.children[child_id].get("retrieval_eligible", True)
                and isinstance(self.retriever.children[child_id].get("source_id"), str)
            }
            if request.scope_source_ids is not None:
                authorized_sources.intersection_update(request.scope_source_ids)
            conversation_state_valid = conversation_state.restrict_sources(authorized_sources)
            state_snapshot = conversation_state.snapshot()
            if conversation_state_valid and state_snapshot.recent_turns:
                active_recent_turns = state_snapshot.recent_turns
            state_writer = (self._conversation_query_rewriter(conversation_state)
                            if self._conversation_query_rewriter is not None
                            else ConversationStateQueryWriter(conversation_state))
            use_state = state_writer.should_use_state(request)
            if (conversation_state_valid and not request.focus_source_ids
                    and state_snapshot.retrieved_source_ids):
                active_focus = frozenset(
                    sid for sid in state_snapshot.retrieved_source_ids[:2]
                    if sid in authorized_sources
                )
                if active_focus:
                    request = replace(request, focus_source_ids=active_focus)
            conversation_resolution_trace = state_writer.resolve_trace(request)
            conversation_resolved_query = conversation_resolution_trace["query"]
            if use_state and not request.context_hint:
                request = replace(
                    request,
                    context_hint=conversation_state.context_hint(include_snippets=False),
                )
            base_planner = (
                planner.planner if isinstance(planner, ConversationAwareMultiHopPlanner)
                else planner
            )
            planner = (ConversationAwareMultiHopPlanner(state_writer, base_planner)
                       if base_planner is not None else state_writer)
        context_hint = (
            request.context_hint
            if (
                (conversation_state is not None and bool(request.context_hint))
                or should_use_context_hint(request.query, request.context_hint)
            )
            else ""
        )
        def current():
            value = validate_authorization(authorize, known)
            if value != initial:
                raise AccessChangedError("authorization changed during RAG; discard and retry")
            return value

        planner_trace = None
        decision = MultiHopDecision()
        if planner is not None:
            if is_explicit_age_comparison(request.query):
                planner_trace = {"status": "bypassed", "reason": "deterministic_age_comparison",
                                 "mode": "direct", "queries": [], "hops": 1,
                                 "requires_synthesis": True}
            else:
                try:
                    planned = planner.plan(request)
                    if not isinstance(planned, MultiHopDecision):
                        raise ValueError("multi-hop planner must return MultiHopDecision")
                    decision = planned
                    planner_trace = {"status": "planned", "mode": decision.mode,
                                     "queries": list(decision.queries), "hops": None,
                                     "requires_synthesis": decision.requires_synthesis}
                except (ValueError, RuntimeError, OSError) as error:
                    decision = MultiHopDecision()
                    planner_trace = {"status": "planner_failed",
                                     "error": error.safe() if callable(getattr(error, "safe", None))
                                     else type(error).__name__, "mode": "direct", "queries": [],
                                     "hops": 1, "requires_synthesis": False}
            current()
        if decision.mode == "rewrite" and decision.queries:
            retrieval_requests = [replace(
                request, query=decision.queries[0], facets=(), context_hint=""
            )]
        else:
            retrieval_requests = [request]
            for query in decision.queries:
                if query.strip() == request.query.strip():
                    continue
                retrieval_requests.append(replace(request, query=query, facets=(), context_hint=""))

        # A conversation-aware planner may resolve an elliptical user query
        # before retrieval. Use that same standalone query for packing and
        # answering. The raw request remains available for audit and state
        # updates, and generic multi-hop planners keep the original question
        # because their subqueries are evidence lookups rather than rewrites.
        answer_query = request.query
        if conversation_resolved_query and conversation_resolved_query != request.query.strip():
            answer_query = conversation_resolved_query
        elif decision.mode == "rewrite" and decision.queries:
            answer_query = decision.queries[0]
        query_understanding_trace = {
            "version": QUERY_UNDERSTANDING_VERSION,
            "original_query": request.query,
            "resolved_query": answer_query,
            "changed": answer_query.strip() != request.query.strip(),
            "source": "conversation_state" if answer_query != request.query else "original",
        }
        if conversation_resolution_trace is not None:
            query_understanding_trace.update({
                "resolution_reason": conversation_resolution_trace.get("reason"),
                "anchor": conversation_resolution_trace.get("anchor", ""),
                "resolution_changed": conversation_resolution_trace.get("changed", False),
            })
        query_understanding_trace["retrieval_queries"] = [
            subrequest.query for subrequest in retrieval_requests
        ]
        if planner_trace is not None:
            planner_trace["hops"] = len(retrieval_requests)
        retrieved_results = [self.retriever.retrieve(subrequest, authorize=current)
                             for subrequest in retrieval_requests]

        # The final-answer route must not depend only on a successful planner
        # response. A malformed/failed plan still leaves the original query's
        # relation or comparison requirements intact; in that case, synthesize
        # over the first-pass evidence instead of sending a multi-hop query to
        # the extractive reader.
        proposition_follow_up = bool(
            conversation_resolution_trace
            and conversation_resolution_trace.get("reason") == "proposition_reference"
        )
        # A planner that has already decomposed the request owns the route
        # decision. Do not re-enable the broad lexical synthesis heuristic for
        # a two-clause deterministic decomposition: the direct contract is
        # cheaper and avoids overlong structured JSON while still using the
        # merged evidence. For a direct decision, retain the legacy heuristic.
        synthesis_required = (
            decision.requires_synthesis
            or (not decision.is_additional and should_synthesize(request.query))
            or is_explicit_age_comparison(request.query)
        )
        # An elliptical proposition turn asks for a source sentence (for
        # example, "Đây là tiền đề khách quan nào?").  Structured synthesis
        # tends to answer from a nearby insurance fact instead of the exact
        # proposition span, so the source-bound reader is the safer final
        # operator while retrieval still keeps both raw and state queries.
        if self._answer_policy_binding == "vi_mrc" and proposition_follow_up:
            synthesis_required = False
        follow_up_trace = None
        follow_up = getattr(planner, "plan_follow_up", None)
        if (planner_trace is not None and planner_trace.get("status") == "planned"
                and callable(follow_up)
                and decision.continue_planning):
            follow_up_trace = {
                "status": "planned", "mode": "iterative",
                "queries": [], "hops": 0, "rounds": [],
                "requires_synthesis": False,
            }
            executed = {subrequest.query.strip() for subrequest in retrieval_requests}
            try:
                for round_index in range(MULTIHOP_FOLLOW_UP_ROUNDS):
                    current_retrieved = _merge_multihop_retrieval(
                        retrieved_results, counter=self.generator.counter, decision=decision,
                    )
                    follow_up_decision = follow_up(
                        request,
                        current_retrieved.get("context", {}).get("items", ()),
                        prior_queries=tuple(executed),
                    )
                    if not isinstance(follow_up_decision, MultiHopDecision):
                        raise ValueError("multi-hop follow-up must return MultiHopDecision")
                    query = next((q.strip() for q in follow_up_decision.queries
                                  if q.strip() not in executed), None)
                    round_trace = {
                        "round": round_index + 1,
                        "mode": follow_up_decision.mode,
                        "queries": [query] if query else [],
                        "hops": 0,
                        "continue_planning": follow_up_decision.continue_planning,
                    }
                    follow_up_trace["rounds"].append(round_trace)
                    if query is None:
                        follow_up_trace["status"] = "complete"
                        follow_up_trace["stop_reason"] = "no_new_query"
                        break
                    current()
                    subrequest = replace(request, query=query, facets=(), context_hint="")
                    retrieved_results.append(self.retriever.retrieve(subrequest, authorize=current))
                    executed.add(query)
                    round_trace["hops"] = 1
                    follow_up_trace["queries"].append(query)
                    follow_up_trace["hops"] += 1
                    follow_up_trace["requires_synthesis"] = True
                    synthesis_required = True
                    if not follow_up_decision.continue_planning:
                        follow_up_trace["status"] = "complete"
                        follow_up_trace["stop_reason"] = "final_query_retrieved"
                        break
                else:
                    follow_up_trace["status"] = "budget_exhausted"
                    follow_up_trace["stop_reason"] = "follow_up_round_limit"
            except (ValueError, RuntimeError, OSError) as error:
                follow_up_trace["status"] = "planner_failed"
                follow_up_trace["error"] = (error.safe() if callable(getattr(error, "safe", None))
                                             else type(error).__name__)
        elif (planner_trace is not None and planner_trace.get("status") == "planned"
              and callable(follow_up)):
            follow_up_trace = {"status": "skipped", "reason": "planner_did_not_request_follow_up"}
        retrieved = _merge_multihop_retrieval(
            retrieved_results, counter=self.generator.counter, decision=decision,
        )
        if len(retrieved_results) > 1 and decision.requires_synthesis:
            retrieved["context"] = _compact_multihop_context(
                retrieved["context"], counter=self.generator.counter, decision=decision,
                queries=tuple(subrequest.query for subrequest in retrieval_requests[1:]),
            )
        if planner_trace is not None:
            merged_trace = {**retrieved["trace"].get("multi_hop", {}), **planner_trace}
            merged_trace["hops"] = len(retrieved_results)
            merged_trace["follow_up"] = follow_up_trace
            merged_trace["requires_synthesis"] = synthesis_required
            retrieved["trace"]["multi_hop"] = merged_trace
            planner_trace = merged_trace
        evidence = evidence_items(retrieved["context"])
        is_conversational_single_hop = bool(active_recent_turns) and (
            not decision.is_additional
            or (
                conversation_resolved_query is not None
                and decision.queries == (conversation_resolved_query,)
                and len(retrieved_results) <= 2
            )
        )
        synthesis_generator_policy = (
            synthesis_required and self._answer_policy_binding not in {
                "extractive", "extractive_fallback", "focused_quotes",
                "source_quotes", "step_by_step",
            }
            and not (
                self._answer_policy_binding == "edu_tutor"
                and (
                    retrieved.get("context", {}).get("mode") == "global_section_overview"
                    or (self._enable_math_tool and needs_math_tool(answer_query))
                    or is_conversational_single_hop
                )
            )
        )
        effective_answer_policy = (
            "direct_answer"
            if self._answer_policy_binding == "baseline" and not synthesis_generator_policy
            else self._answer_policy_binding
        )
        prompt_policy = ("reasoned_synthesis" if synthesis_generator_policy else
                         "direct_answer" if self._answer_policy_binding == "vi_mrc" else
                         effective_answer_policy)
        fitted_result = fit_evidence(
            evidence,
            build_messages=lambda records: _messages_for_policy(
                answer_query, records, context_hint, prompt_policy,
                recent_turns=active_recent_turns,
            ),
            count_messages=self.generator.count_messages,
            context_tokens=self.generator.context_tokens,
            max_new_tokens=self.generator.max_new_tokens,
        )
        fitted = fitted_result["evidence"]
        fitted_messages = fitted_result["messages"]
        prompt_tokens = fitted_result["prompt_tokens"]
        dropped = fitted_result["dropped_evidence_ids"]
        evidence_diagnostic = {
            "retrieved_item_ids": [item.get("id") for item in evidence
                                    if isinstance(item, dict)],
            "fitted_item_ids": [item.get("id") for item in fitted
                                 if isinstance(item, dict)],
            "dropped_item_ids": list(dropped),
            "retrieved_source_ids": [
                item.get("record", {}).get("source_id")
                for item in evidence if isinstance(item, dict)
                and isinstance(item.get("record"), dict)
            ],
            "fitted_source_ids": [
                item.get("record", {}).get("source_id")
                for item in fitted if isinstance(item, dict)
                and isinstance(item.get("record"), dict)
            ],
        }
        # Dropping whole records preserves source positions; never crop evidence
        # text or rewrite it to fit a generator's tokenizer/template.
        current()
        raw, answer = None, {"status": "insufficient_evidence", "claims": [], "answer": "",
                            "citation_location_verified": False, "semantic_grounding_verified": False}
        generation_seconds, failure, reader_trace = 0., None, None
        answer_strategy = ("vi_mrc" if self._answer_policy_binding == "vi_mrc"
                           else "generator:" + effective_answer_policy)
        answer_strategy_trace = None
        fallback_error, primary_raw = None, None
        verification, verification_seconds = None, 0.
        reader_probe = None
        direct_extractive_probe = bool(
            synthesis_generator_policy and self._answer_policy_binding == "vi_mrc"
            and not decision.requires_synthesis and len(retrieved_results) == 1
            and conversation_resolution_trace is None
            and not should_plan(request.query, context_hint, allow_follow_up=False)
            and not has_explicit_composition_target(answer_query)
            and request.query.count("?") + request.query.count("？") < 2
            and not is_boolean_query(answer_query)
            and not is_explicit_age_comparison(answer_query)
            and solve_explicit_alias_list(answer_query, fitted) is None
            and solve_bilingual_award_alias(answer_query, fitted) is None
        )
        # A multi-clause question can still be a single source sentence. Give
        # the source-bound reader one bounded probe first; if it returns a
        # complete same-source span, avoid an unnecessary hosted synthesis
        # round. Cross-source/dependent questions continue to the structured
        # synthesis path.
        if (synthesis_generator_policy and self._answer_policy_binding == "vi_mrc"
                and (direct_extractive_probe
                     or request.query.count("?") + request.query.count("？") >= 2)):
            # Prefer a deterministic complete source sentence when it covers
            # all requested clauses. This preserves the first clause that a
            # span head may otherwise drop and avoids a hosted synthesis call.
            deterministic_probe = (
                solve_source_bound_multifact(answer_query, fitted)
                if request.query.count("?") + request.query.count("？") >= 2 else None
            )
            if deterministic_probe is None:
                probe_limit = getattr(self.mrc_reader, "top_passages", 3)
                probe_evidence = list(fitted[:probe_limit])
                adaptive_probe = getattr(self.mrc_reader, "answer_adaptive", None)
                reader_probe = (
                    adaptive_probe(answer_query, probe_evidence)
                    if callable(adaptive_probe)
                    else self.mrc_reader.answer(answer_query, probe_evidence)
                )
                if direct_extractive_probe:
                    probe_margin = (reader_probe.get("candidate") or {}).get("null_margin")
                    retry_threshold = getattr(
                        self.mrc_reader, "retry_margin_threshold",
                        getattr(self.mrc_reader, "null_margin_threshold", 5.0),
                    )
                    if not (
                        reader_probe.get("status") == "answered"
                        and isinstance(probe_margin, (int, float))
                        and probe_margin >= retry_threshold
                    ):
                        reader_probe = None
                    else:
                        synthesis_generator_policy = False
                elif not (
                    reader_probe.get("status") == "answered"
                    and isinstance(reader_probe.get("candidate"), dict)
                    and reader_probe["candidate"].get("complete_multiclause")
                ):
                    reader_probe = None
                else:
                    synthesis_generator_policy = False
        if evidence and not fitted:
            failure, answer["status"] = "prompt_budget_exhausted", "generation_failed"
        visual_evidence_attached = []
        math_tool_trace = {"status": "disabled"}
        if fitted:
            begin = time.perf_counter()
            try:
                if synthesis_generator_policy:
                    deterministic_aliases = solve_explicit_alias_list(answer_query, fitted)
                    deterministic_bilingual_alias = (
                        solve_bilingual_award_alias(answer_query, fitted)
                        if deterministic_aliases is None else None
                    )
                    deterministic_age = solve_explicit_age_comparison(answer_query, fitted)
                    deterministic_multifact = (
                        solve_source_bound_multifact(answer_query, fitted)
                        if self._answer_policy_binding == "vi_mrc"
                        and deterministic_aliases is None and deterministic_bilingual_alias is None
                        and deterministic_age is None else None
                    )
                    deterministic = (deterministic_aliases or deterministic_bilingual_alias
                                     or deterministic_multifact or deterministic_age)
                    if deterministic is not None:
                        raw = {"finish_reason": "stop", "text": json.dumps(
                            deterministic, ensure_ascii=False,
                        )}
                        answer, synthesis_trace = validate_reasoned_synthesis(
                            raw, fitted, query=answer_query,
                        )
                        answer_strategy = (
                            "reasoning:source_bound_alias_list" if deterministic_aliases is not None
                            else "reasoning:source_bound_bilingual_award_alias"
                            if deterministic_bilingual_alias is not None
                            else "reasoning:source_bound_multipart"
                            if deterministic_multifact is not None
                            else "reasoning:deterministic_age_comparison"
                        )
                        answer_strategy_trace = {"strategy": answer_strategy,
                                                 "reason": (
                                                     "complete_alias_list_in_source"
                                                     if deterministic_aliases is not None else
                                                     "bilingual_alias_and_award_receipt_in_sources"
                                                     if deterministic_bilingual_alias is not None else
                                                     "distinct_requested_entities_in_source_sentences"
                                                     if deterministic_multifact is not None else
                                                     "both_birth_dates_in_evidence"
                                                 ),
                                                 "synthesis": synthesis_trace}
                    else:
                        answer_strategy = ("generator:structured_synthesis" if synthesis_required
                                           else "generator:structured_evidence_answer")
                        raw = self._generate(
                            fitted_messages,
                            reasoned_synthesis_schema(fitted),
                            thinking=True,
                        )
                        repair_info = None
                        try:
                            answer, synthesis_trace = validate_reasoned_synthesis(
                                raw, fitted, query=answer_query,
                            )
                        except ValueError as first_validation_error:
                            # A length-truncated JSON response cannot be fixed by
                            # retrying the same verbose synthesis schema under the
                            # same output token cap; fall through immediately to
                            # the compact direct-answer fallback.
                            if (isinstance(raw, dict) and raw.get("finish_reason") == "length"
                                    and str(first_validation_error) in {"invalid_answer_json", "generation_not_complete"}):
                                raise
                            repair_messages = copy.deepcopy(fitted_messages)
                            repair_messages[0]["content"] += (
                                "\nYour previous JSON failed deterministic validation with code "
                                f"{str(first_validation_error)[:100]}. Re-read the evidence and return "
                                "one corrected JSON object matching the schema. Use exact source quotes, "
                                "only earlier indexes for dependencies, null for independent facts, and "
                                "cite only sources in the selected fact dependency closure. Do not add "
                                "facts that the evidence does not establish."
                            )
                            if str(first_validation_error) == "reasoned_boolean_entity_type_conflict":
                                repair_messages[0]["content"] += (
                                    " Do not relabel entity types merely to preserve an affirmative answer. "
                                    "Ground each geographic type in its exact quote. If the selected facts "
                                    "establish different entity types, answer no. If the required type remains "
                                    "ambiguous, return insufficient_evidence."
                                )
                            repair_tokens = self.generator.count_messages(repair_messages)
                            if repair_tokens + self.generator.max_new_tokens > self.generator.context_tokens:
                                raise
                            current()
                            repair_raw = self._generate(
                                repair_messages,
                                reasoned_synthesis_schema(fitted),
                                thinking=True,
                            )
                            current()
                            raw = repair_raw
                            try:
                                answer, synthesis_trace = validate_reasoned_synthesis(
                                    raw, fitted, query=answer_query,
                                )
                            except ValueError as repair_validation_error:
                                answer_strategy_trace = {
                                    "strategy": answer_strategy,
                                    "reason": "multi_hop_or_reasoning_query",
                                    "repair_attempted": True,
                                    "first_validation_error": str(first_validation_error),
                                    "repair_validation_error": str(repair_validation_error),
                                }
                                raise
                            answer_strategy = "generator:structured_synthesis_repaired"
                            synthesis_trace["repair_attempted"] = True
                            synthesis_trace["first_validation_error"] = str(first_validation_error)
                            repair_info = {"repair_attempted": True,
                                           "first_validation_error": str(first_validation_error)}
                        answer_strategy_trace = {
                            "strategy": answer_strategy,
                            "reason": ("multi_hop_or_reasoning_query" if synthesis_required
                                       else "baseline_generator_contract"),
                            "selective_thinking": self._selective_thinking,
                            "synthesis": synthesis_trace,
                            **(repair_info or {}),
                        }
                    if not answer["claims"] and decision.is_additional and retrieved_results:
                        original_evidence = _authorized_mrc_tail(
                            evidence_items(retrieved_results[0]["context"]),
                            retrieved_results[0], self.retriever, initial,
                            limit=max(12, len(retrieved_results[0].get("context", {}).get("items", ()))),
                        )
                        original_synthesis = (
                            should_synthesize(answer_query) or is_explicit_age_comparison(answer_query)
                        )
                        original_prompt_policy = (
                            "reasoned_synthesis" if original_synthesis else "direct_answer"
                        )
                        original_fit = fit_evidence(
                            original_evidence,
                            build_messages=lambda records: _messages_for_policy(
                                answer_query, records, context_hint, original_prompt_policy,
                                recent_turns=active_recent_turns,
                            ),
                            count_messages=self.generator.count_messages,
                            context_tokens=self.generator.context_tokens,
                            max_new_tokens=self.generator.max_new_tokens,
                        )
                        original_fitted = original_fit["evidence"]
                        if original_fitted:
                            original_answer = None
                            original_fallback_error = None
                            try:
                                current()
                                original_raw = self.generator.generate(
                                    original_fit["messages"],
                                    reasoned_synthesis_schema(original_fitted)
                                    if original_synthesis else
                                    answer_schema(original_fitted, policy="direct_answer"),
                                )
                                current()
                                if original_synthesis:
                                    original_answer, original_synthesis_trace = validate_reasoned_synthesis(
                                        original_raw, original_fitted, query=answer_query,
                                    )
                                else:
                                    original_answer = validate_answer(
                                        original_raw, original_fitted, policy="direct_answer",
                                    )
                            except (ValueError, RuntimeError, OSError) as error:
                                original_answer = None
                                original_fallback_error = type(error).__name__
                            if original_fallback_error is None:
                                original_fallback_error = original_answer.get("status", "invalid_answer")
                            if original_answer is not None and original_answer.get("status") == "answered":
                                previous_strategy = answer_strategy
                                retrieved = copy.deepcopy(retrieved_results[0])
                                retrieved.setdefault("trace", {})["answer_evidence_fallback"] = "original_query"
                                evidence = original_evidence
                                fitted_result = original_fit
                                fitted = original_fitted
                                fitted_messages = original_fit["messages"]
                                prompt_tokens = original_fit["prompt_tokens"]
                                dropped = original_fit["dropped_evidence_ids"]
                                evidence_diagnostic = {
                                    "retrieved_item_ids": [item.get("id") for item in evidence],
                                    "fitted_item_ids": [item.get("id") for item in fitted],
                                    "dropped_item_ids": list(dropped),
                                    "retrieved_source_ids": [
                                        item.get("record", {}).get("source_id") for item in evidence
                                    ],
                                    "fitted_source_ids": [
                                        item.get("record", {}).get("source_id") for item in fitted
                                    ],
                                }
                                raw = original_raw
                                answer = original_answer
                                answer_strategy = (
                                    "generator:original_evidence_synthesis_fallback"
                                    if original_synthesis else "generator:original_evidence_direct_fallback"
                                )
                                answer_strategy_trace = {
                                    "strategy": answer_strategy,
                                    "reason": "planned_evidence_insufficient",
                                    "previous_strategy": previous_strategy,
                                    **({"synthesis": original_synthesis_trace}
                                       if original_synthesis else {}),
                                }
                                fallback_error = "planned_evidence_insufficient_original_query_fallback"
                        if not answer["claims"]:
                            answer_strategy_trace["original_evidence_fallback_error"] = original_fallback_error
                    if answer["claims"]:
                        claim = answer["claims"][0]
                        localized = localize_boolean_answer(answer_query, claim["text"])
                        if localized != claim["text"]:
                            claim["text"] = localized
                            answer["answer"] = localized + " " + " ".join(
                                f"[{cite['id']}]" for cite in claim["evidence"]
                            )
                            answer_strategy_trace["answer_localization"] = "vietnamese_boolean"
                elif self._answer_policy_binding == "vi_mrc":
                    reader_limit = getattr(self.mrc_reader, "top_passages", 3)
                    reader_evidence = list(fitted[:reader_limit])
                    reader_query = answer_query
                    adaptive_answer = getattr(self.mrc_reader, "answer_adaptive", None)
                    reader_result = reader_probe or (
                        adaptive_answer(reader_query, reader_evidence)
                        if callable(adaptive_answer)
                        else self.mrc_reader.answer(reader_query, reader_evidence)
                    )
                    reader_trace = {"primary": reader_result,
                                    "query_resolution": (
                                        "conversation_state" if reader_query != request.query else "original"
                                    )}
                    answer = answer_from_result(reader_result, reader_evidence)
                    if reader_probe is not None:
                        answer_strategy = (
                            "vi_mrc:direct_extractive_first" if direct_extractive_probe
                            else "vi_mrc:multiclause_source_span"
                        )
                        answer_strategy_trace = {
                            "strategy": answer_strategy,
                            "reason": (
                                "confident_span_before_heuristic_synthesis"
                                if direct_extractive_probe else "same_source_complete_span"
                            ),
                        }
                    # If the packed context did not contain a confident span,
                    # inspect only the next ranked, authorized children.  This
                    # preserves the cheap one-passage path and prevents a
                    # reader miss at rank 9..N from becoming an abstention.
                    if (answer["status"] == "insufficient_evidence"
                            and reader_limit > len(reader_evidence)):
                        current()
                        tail_evidence = _authorized_mrc_tail(
                            reader_evidence, retrieved, self.retriever, initial,
                            limit=reader_limit,
                        )
                        if len(tail_evidence) > len(reader_evidence):
                            original_reader_count = len(reader_evidence)
                            added_tail_items = list(tail_evidence[original_reader_count:])
                            tail_result = (
                                adaptive_answer(reader_query, tail_evidence)
                                if callable(adaptive_answer)
                                else self.mrc_reader.answer(reader_query, tail_evidence)
                            )
                            current()
                            tail_answer = answer_from_result(tail_result, tail_evidence)
                            tail_margin = (tail_result.get("candidate") or {}).get("null_margin")
                            tail_margin_floor = getattr(self.mrc_reader, "retry_margin_threshold", 5.0)
                            tail_accepted = _mrc_tail_answer_is_confident(
                                tail_result, tail_answer, self.mrc_reader,
                            )
                            reader_trace["tail"] = {
                                "status": tail_result.get("status"),
                                "passage_limit": len(tail_evidence),
                                "added_item_ids": [item["id"] for item in tail_evidence[len(reader_evidence):]],
                                "null_margin": tail_margin,
                                "margin_floor": tail_margin_floor,
                                "accepted": tail_accepted,
                            }
                            if tail_accepted:
                                answer = tail_answer
                                reader_result = tail_result
                                reader_evidence = tail_evidence
                                reader_trace["primary"] = reader_result
                                reader_trace["query_resolution"] = (
                                    "conversation_state" if reader_query != request.query else "original"
                                )
                                cited_ids = {
                                    citation.get("id")
                                    for claim in answer.get("claims", ())
                                    for citation in claim.get("evidence", ())
                                    if isinstance(citation, dict)
                                }
                                fitted.extend(
                                    item for item in added_tail_items
                                    if item.get("id") in cited_ids
                                    and item.get("id") not in {e.get("id") for e in fitted}
                                )
                    if answer["status"] == "insufficient_evidence" and self.mrc_recovery is not None:
                        eligible_source_ids = {
                            self.retriever.children[cid]["source_id"]
                            for cid in initial
                            if self.retriever.children[cid].get("retrieval_eligible", True)
                            and (request.scope_source_ids is None
                                 or self.retriever.children[cid]["source_id"] in request.scope_source_ids)
                        }
                        original_source_ids = [
                            item.get("record", {}).get("source_id") or item.get("source_id")
                            for item in fitted
                        ]
                        recovered_ids = self.mrc_recovery.rank_sources(
                            answer_query,
                            original_source_ids=original_source_ids,
                            eligible_source_ids=sorted(eligible_source_ids),
                        )
                        recovered_evidence = self.mrc_recovery.evidence(recovered_ids)
                        recovery_result = None
                        if recovered_evidence:
                            current()
                            recovery_result = (
                                adaptive_answer(answer_query, recovered_evidence)
                                if callable(adaptive_answer)
                                    else self.mrc_reader.answer(answer_query, recovered_evidence)
                            )
                            current()
                            candidate = recovery_result.get("candidate")
                            accepted = isinstance(candidate, dict) and candidate.get("null_margin", float("-inf")) > getattr(
                                self.mrc_recovery, "margin_floor", 0.0
                            )
                            if not accepted:
                                temporal = relative_event_candidate(
                                    answer_query, recovery_result, recovered_evidence
                                )
                                if temporal is not None:
                                    recovery_result = {
                                        **recovery_result,
                                        "status": "answered",
                                        "candidate": temporal,
                                    }
                                    accepted = True
                            if accepted:
                                answer = answer_from_result(recovery_result, recovered_evidence)
                                fallback_error = "mrc_lexical_date_recovery"
                        reader_trace["recovery"] = {
                            "source_ids": recovered_ids,
                            "result": recovery_result,
                        }
                    # Vi-MRC is deliberately the fast, source-span-first path,
                    # but an abstention is not proof that the packed evidence
                    # is insufficient.  Give the already-fitted evidence one
                    # bounded direct-answer generation attempt before refusing.
                    # The normal answer validator still requires cited IDs from
                    # that evidence, so this cannot widen retrieval or invent a
                    # source.  This path is only reached after the local reader
                    # and authorized recovery both abstain.
                    if (self._mrc_generator_fallback
                            and answer["status"] == "insufficient_evidence" and fitted):
                        try:
                            fallback_raw = self.generator.generate(
                                fitted_messages,
                                answer_schema(fitted, policy="direct_answer"),
                            )
                            fallback_answer = validate_answer(
                                fallback_raw, fitted, policy="direct_answer"
                            )
                            reader_trace["generator_fallback"] = {
                                "status": fallback_answer.get("status"),
                                "raw_response_sha256": fallback_answer.get(
                                    "raw_response_sha256"
                                ),
                            }
                            if fallback_answer["status"] == "answered":
                                answer = fallback_answer
                                answer_strategy = "generator:mrc_abstention_fallback"
                                fallback_error = "mrc_reader_abstention"
                        except (ValueError, RuntimeError, OSError) as error:
                            # A failed fallback is observability data, not a
                            # reason to convert an otherwise safe abstention
                            # into a generation failure.
                            reader_trace["generator_fallback"] = {
                                "status": "failed",
                                "error": type(error).__name__,
                            }
                else:
                    gen_messages = fitted_messages
                    if self._enable_math_tool:
                        math_tool_trace = plan_and_compute_math(answer_query, fitted, self.generator)
                        if math_tool_trace.get("status") == "computed" and math_tool_trace.get("hint"):
                            combined_hint = (
                                f"{context_hint}\n{math_tool_trace['hint']}".strip()
                                if context_hint else math_tool_trace["hint"]
                            )
                            gen_messages = _messages_for_policy(
                                answer_query, fitted, combined_hint, prompt_policy,
                                recent_turns=active_recent_turns,
                            )
                    if self._enable_visual_evidence:
                        gen_messages, visual_evidence_attached = attach_visual_evidence(
                            gen_messages, fitted, query=answer_query,
                            max_images=self._max_visual_evidence,
                        )
                    raw = self.generator.generate(gen_messages, _answer_schema_for_policy(
                        fitted, effective_answer_policy))
                    try:
                        answer = _validate_answer_for_policy(raw, fitted, effective_answer_policy)
                    except ValueError as error:
                        if effective_answer_policy != "extractive_fallback" \
                                or str(error) not in EXTRACTIVE_FALLBACK_ERRORS:
                            raise
                        fallback_error, primary_raw = str(error), raw
                        raw = self.generator.generate(
                            messages_for(answer_query, fitted, context_hint, policy="direct_answer"),
                            answer_schema(fitted, policy="direct_answer"))
                        answer = validate_answer(raw, fitted, policy="direct_answer")
                    if self._citation_alignment_binding == "bm25":
                        answer = align_quotes(answer, fitted)
            except (ValueError, RuntimeError, OSError) as error:
                direct_fallback_handled = False
                # Structured synthesis is an optional answer contract, not a
                # reason to fail a grounded request when a hosted generator
                # truncates its JSON. Retry once with the smaller direct
                # contract over the exact same fitted evidence. This keeps
                # citations and authorization unchanged while protecting the
                # production path from transient structured-output failures.
                if (synthesis_generator_policy
                        and self._answer_policy_binding != "vi_mrc"
                        and fitted):
                    try:
                        current()
                        fb_policy = (
                            "edu_tutor"
                            if self._answer_policy_binding == "edu_tutor"
                            else "direct_answer"
                        )
                        fallback_messages = _messages_for_policy(
                            answer_query, fitted, context_hint, fb_policy,
                            recent_turns=active_recent_turns,
                        )
                        fallback_raw = self.generator.generate(
                            fallback_messages, answer_schema(fitted, policy=fb_policy)
                        )
                        current()
                        fallback_answer = validate_answer(
                            fallback_raw, fitted, policy=fb_policy
                        )
                        if fallback_answer.get("status") in {"answered", "misconception_corrected"}:
                            raw = fallback_raw
                            answer = fallback_answer
                            failure = None
                            fallback_error = (
                                "structured_synthesis_fallback_to_edu_tutor"
                                if fb_policy == "edu_tutor"
                                else "structured_synthesis_fallback_to_direct"
                            )
                            answer_strategy = f"generator:{fb_policy}_synthesis_fallback"
                            answer_strategy_trace = {
                                "strategy": answer_strategy,
                                "reason": "structured_synthesis_validation_failed",
                                "synthesis_error": str(error),
                            }
                            direct_fallback_handled = True
                    except (ValueError, RuntimeError, OSError):
                        direct_fallback_handled = False
                if (not direct_fallback_handled
                        and self._answer_policy_binding == "edu_tutor"
                        and fitted
                        and type(error) is ValueError
                        and str(error) in {
                            "invalid_answer_json", "invalid_answer_schema",
                            "answer_status_claims_conflict", "invalid_claim_schema",
                            "invalid_citation_schema", "invalid_media_ref",
                            "general_knowledge_note_cannot_cite_sources",
                        }):
                    try:
                        current()
                        repair_messages = list(gen_messages) + [{
                            "role": "user",
                            "content": (
                                f"Your previous JSON failed schema check ({error}). "
                                "Return valid JSON strictly matching the required schema: "
                                "if status is 'answered' or 'misconception_corrected', claims MUST be non-empty; "
                                "if status is 'insufficient_evidence' or 'needs_clarification', claims MUST be empty []."
                            ),
                        }]
                        repair_raw = self.generator.generate(
                            repair_messages,
                            answer_schema(fitted, policy="edu_tutor"),
                        )
                        current()
                        repair_answer = validate_answer(
                            repair_raw, fitted, policy="edu_tutor"
                        )
                        raw = repair_raw
                        answer = repair_answer
                        failure = None
                        fallback_error = f"edu_tutor_schema_retry:{error}"
                        direct_fallback_handled = True
                    except (ValueError, RuntimeError, OSError):
                        direct_fallback_handled = False
                if direct_fallback_handled:
                    pass
                elif self._answer_policy_binding == "vi_mrc" and answer_strategy == "vi_mrc":
                    failure = "mrc_reader_failed"
                    answer = {**answer, "status": "generation_failed"}
                elif self._answer_policy_binding == "vi_mrc":
                    # Structured synthesis is the preferred route for
                    # multi-hop/proposition questions, but a malformed or
                    # over-constrained generator response must not turn a
                    # source-bound answer into a hard failure.  The local MRC
                    # reader is an authorized extractive fallback: it cannot
                    # invent a claim and it keeps the same fitted evidence.
                    fallback_reader = self.mrc_reader
                    if fallback_reader is not None and fitted:
                        try:
                            current()
                            fallback_limit = max(
                                1, min(len(fitted), int(getattr(
                                    fallback_reader, "top_passages", len(fitted)
                                )))
                            )
                            fallback_evidence = list(fitted[:fallback_limit])
                            fallback_adaptive = getattr(
                                fallback_reader, "answer_adaptive", None
                            )
                            fallback_result = (
                                fallback_adaptive(answer_query, fallback_evidence)
                                if callable(fallback_adaptive)
                                else fallback_reader.answer(answer_query, fallback_evidence)
                            )
                            current()
                            fallback_answer = answer_from_result(
                                fallback_result, fallback_evidence
                            )
                            reader_trace = {
                                "synthesis_fallback": fallback_result,
                                "query_resolution": (
                                    "conversation_state"
                                    if answer_query != request.query else "original"
                                ),
                            }
                            if fallback_answer.get("status") == "answered":
                                answer = fallback_answer
                                failure = "structured_synthesis_fallback_to_mrc"
                                answer_strategy = "vi_mrc:synthesis_fallback"
                                answer_strategy_trace = {
                                    "strategy": answer_strategy,
                                    "reason": "structured_synthesis_validation_failed",
                                    "synthesis_error": str(error),
                                }
                            else:
                                failure = "multi_hop_answer_failed"
                                answer = {**answer, "status": "generation_failed"}
                        except (ValueError, RuntimeError, OSError) as fallback_exc:
                            reader_trace = {
                                "synthesis_fallback": None,
                                "fallback_error": type(fallback_exc).__name__,
                            }
                            failure = "multi_hop_answer_failed"
                            answer = {**answer, "status": "generation_failed"}
                    else:
                        failure = "multi_hop_answer_failed"
                        answer = {**answer, "status": "generation_failed"}
                else:
                    failure = str(error) if (isinstance(error, SourceBoundSchemaError)
                        or (type(error) is ValueError and str(error) in {
                        "generation_not_complete", "invalid_generation_text", "invalid_answer_json",
                        "invalid_answer_schema", "answer_status_claims_conflict", "invalid_claim_schema",
                        "invalid_citation_schema", "citation_quote_not_in_evidence", "citation_quote_lacks_source_mapping",
                        "focused_quote_required", "source_quote_required", "citation_quote_not_in_source_enum",
                        "general_knowledge_note_cannot_cite_sources", "invalid_media_ref"
                    })) else "generator_or_output_validation_failed"
                    if self._citation_alignment_binding == "bm25":
                        answer = {"status": "generation_failed", "claims": [], "answer": "",
                                  "citation_location_verified": False,
                                  "semantic_grounding_verified": False}
                    else:
                        answer = {**answer, "status": "generation_failed"}
            generation_seconds = time.perf_counter() - begin
        if self._verifier is not None and answer.get("status") == "answered" and answer.get("claims"):
            # Optional second-pass claim review: the verifier may only filter
            # original claims, never rewrite them. A completed review that keeps
            # no claim downgrades the answer to insufficient_evidence instead of
            # letting an unsupported answer through.
            begin = time.perf_counter()
            try:
                cited = []
                for claim in answer["claims"]:
                    for cite in claim["evidence"]:
                        if cite["id"] not in cited:
                            cited.append(cite["id"])
                cited_set = set(cited)
                subset = [item for item in fitted if item["id"] in cited_set][:12]
                # One retry: the reviewer occasionally paraphrases its required
                # exact quote, which fails validation deterministically at temp 0.
                verify_query = answer_query
                if active_recent_turns and answer_query == request.query:
                    last_q, last_a = active_recent_turns[-1]
                    verify_query = (
                        f"[Ngữ cảnh lượt trước: Q: {str(last_q)[:120]} | A: {str(last_a)[:120]}] "
                        f"{answer_query}"
                    )
                for attempt in range(2):
                    verification = self._verifier.verify(verify_query, copy.deepcopy(answer),
                                                         copy.deepcopy(subset))
                    if verification.get("state") != "verifier_error" or attempt == 1:
                        break
            except Exception:
                verification = {"state": "verifier_error", "error_code": "verifier_runtime_failed"}
            verification_seconds = time.perf_counter() - begin
            current()  # The added model call must not outlive a mid-review revocation.
            if verification.get("state") == "verifier_error" and self._on_verifier_error == "refuse":
                # Fail closed: an answer whose claims could not be checked is
                # treated as unsupported rather than passed through unverified.
                answer = {**answer, "status": "insufficient_evidence", "claims": [], "answer": "",
                          **({"media_refs": [], "returned_assets": []} if "media_refs" in answer else {}),
                          "semantic_grounding_verified": False}
            elif verification.get("state") == "completed":
                kept = verification.get("claims", [])
                originals = answer["claims"]
                cursor, valid_subset = 0, isinstance(kept, list)
                for claim in kept if valid_subset else []:
                    while cursor < len(originals) and originals[cursor] != claim:
                        cursor += 1
                    if cursor == len(originals):
                        valid_subset = False
                        break
                    cursor += 1
                if valid_subset and verification.get("all_filtered") is (not bool(kept)):
                    rebuilt = "\n".join(c["text"] + " " + " ".join(
                        f"[{e['id']}]" for e in c["evidence"]) for c in kept)
                    gen_note = answer.get("general_knowledge_note", "") if kept else ""
                    if kept and gen_note:
                        rebuilt = (
                            f"{rebuilt}\n[Kiến thức chung bổ sung - không trích từ tài liệu lớp]: {gen_note}"
                        )
                    answer = {**answer, "claims": copy.deepcopy(kept),
                              "status": "answered" if kept else "insufficient_evidence",
                              "answer": rebuilt,
                              **({"general_knowledge_note": gen_note, "has_general_knowledge": bool(gen_note)}
                                 if "general_knowledge_note" in answer else {}),
                              **({"media_refs": answer["media_refs"] if kept else [],
                                  "returned_assets": answer.get("returned_assets", []) if kept else []}
                                 if "media_refs" in answer else {}),
                              "semantic_grounding_verified": True}
        current()  # No answer, citation or source trace survives mid-generation revocation.
        result = {**answer, "version": self.identity["version"], "answer_version": self.identity["answer_version"], "retrieval": retrieved,
            "evidence": fitted, "identity": copy.deepcopy(self.identity),
            "trace": {"total_seconds": time.perf_counter() - started,
                "generation_seconds": generation_seconds, "prompt_tokens": prompt_tokens,
                "generation_failure": failure, "dropped_evidence_ids": dropped,
                "evidence_diagnostic": evidence_diagnostic,
                "claim_verification": verification,
                "claim_verification_seconds": verification_seconds,
                "finish_reason": raw.get("finish_reason") if isinstance(raw, dict) else None,
                "raw_generation_text": raw.get("text") if isinstance(raw, dict) else None,
                "usage": raw.get("usage", {}) if isinstance(raw, dict) else {},
                "answer_policy": self._answer_policy_binding,
                "answer_strategy": answer_strategy,
                "effective_answer_version": answer.get("version", self.identity["answer_version"]),
                "answer_strategy_trace": answer_strategy_trace,
                "mrc_reader": reader_trace,
                "answer_fallback": fallback_error,
                "query_understanding": query_understanding_trace,
                "primary_raw_generation_text": primary_raw.get("text") if isinstance(primary_raw, dict) else None,
                "primary_usage": primary_raw.get("usage", {}) if isinstance(primary_raw, dict) else {},
                "citation_alignment": self._citation_alignment_binding,
                "quote_alignment_version": ALIGNMENT_VERSION if self._citation_alignment_binding == "bm25" else None,
                "visual_evidence_attached": visual_evidence_attached,
                "math_tool": math_tool_trace,
                "server_timings": raw.get("server_timings", {}) if isinstance(raw, dict) else {},
                **({"multi_hop": planner_trace} if planner_trace is not None else {})},
            "grants_authorization": False, "certifies_answer_correctness": False}
        if conversation_state is not None:
            conversation_state.record_result(request, result)
            result["trace"]["conversation_state"] = {
                "status": "updated",
                "invalidated_previous_state": conversation_state_valid is False,
                "identity": copy.deepcopy(conversation_state.identity),
                "turn_count": conversation_state.snapshot().turn_count,
            }
        return result
