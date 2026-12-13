"""Multi-hop retrieval merge, context compaction, and authorized MRC tail helpers."""
from __future__ import annotations

import copy
import re
import unicodedata

from .packing.evidence_budget import fit_evidence
from .retrieval.retrieval import AccessChangedError, authorize as validate_authorization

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

