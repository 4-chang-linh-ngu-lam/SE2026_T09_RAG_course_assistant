from __future__ import annotations

import copy


NEED_COVERAGE_VERSION = "idp-need-coverage-packing-1"


def _render(items):
    return "\n\n".join(f"[{item['id']}]\n{item['text']}" for item in items)


def _payload_key(item):
    return " ".join(item["text"].split())


def _preferred_item(result):
    items = list(result.get("context", {}).get("items", ()))
    if not items:
        return None
    passes = result.get("trace", {}).get("passes", ())
    seeds = passes[-1].get("primary_seeds", ()) if passes else ()
    for seed in seeds:
        for item in items:
            if item.get("id") == seed or seed in item.get("child_ids", ()):
                return item
    return items[0]


def pack_need_coverage(results, needs, *, counter, max_tokens):
    if not results or len(results) != len(needs):
        raise ValueError("one authorized retrieval result is required for every evidence need")
    if type(max_tokens) is not int or max_tokens < 1:
        raise ValueError("max_tokens must be a positive integer")
    if not callable(getattr(counter, "count", None)):
        raise ValueError("a real token counter is required")
    for result in results:
        for item in result.get("context", {}).get("items", ()):
            if not isinstance(item.get("id"), str) or not isinstance(item.get("text"), str):
                raise ValueError("evidence items require string IDs and text")
    selected = []
    selected_payloads = {}
    allocated = {}
    unallocated = []
    for result, need in zip(results, needs):
        if not need.required:
            continue
        item = _preferred_item(result)
        if item is None:
            unallocated.append(need.need_id)
            continue
        key = _payload_key(item)
        if key in selected_payloads:
            allocated[need.need_id] = selected[selected_payloads[key]]["id"]
            continue
        candidate = copy.deepcopy(item)
        if counter.count(_render(selected + [candidate])) > max_tokens:
            unallocated.append(need.need_id)
            continue
        selected_payloads[key] = len(selected)
        selected.append(candidate)
        allocated[need.need_id] = candidate["id"]
    attempted = set(selected_payloads)
    dropped = []
    max_items = max((len(result.get("context", {}).get("items", ())) for result in results), default=0)
    for index in range(max_items):
        for result, need in zip(results, needs):
            items = result.get("context", {}).get("items", ())
            if index >= len(items):
                continue
            item = items[index]
            key = _payload_key(item)
            if key in attempted:
                continue
            attempted.add(key)
            candidate = copy.deepcopy(item)
            if counter.count(_render(selected + [candidate])) > max_tokens:
                dropped.append(candidate)
                continue
            selected_payloads[key] = len(selected)
            selected.append(candidate)
    required_ids = {need.need_id for need in needs if need.required}
    uncovered = sorted(required_ids - set(allocated))
    context_text = _render(selected)
    return {
        "version": NEED_COVERAGE_VERSION,
        "context": context_text,
        "items": selected,
        "budget_count": counter.count(context_text),
        "budget_unit": counter.identity["unit"],
        "seed_child_ids": list(dict.fromkeys(
            child_id for item in selected for child_id in item.get("child_ids", ())
        )),
        "skipped_budget_child_ids": list(dict.fromkeys(
            child_id for item in dropped for child_id in item.get("child_ids", (item["id"],))
        )),
        "dropped_item_ids": [item["id"] for item in dropped],
        "added_context_child_ids": [],
        "mode": "need_coverage",
        "grants_authorization": False,
        "need_coverage": {
            "allocation_complete": not uncovered,
            "allocated": allocated,
            "unallocated_required_need_ids": uncovered,
            "reported_unallocated_need_ids": list(dict.fromkeys(unallocated)),
            "semantic_answerability_claimed": False,
        },
    }


def merge_need_results(results, needs, *, counter, max_tokens):
    if not results or len(results) != len(needs):
        raise ValueError("one result is required for every evidence need")
    context = pack_need_coverage(results, needs, counter=counter, max_tokens=max_tokens)
    ranked_ids, seen_ids = [], set()
    max_rank = max(len(result.get("ranked_child_ids", ())) for result in results)
    for rank in range(max_rank):
        for result in results:
            ranked = result.get("ranked_child_ids", ())
            if rank < len(ranked) and ranked[rank] not in seen_ids:
                seen_ids.add(ranked[rank])
                ranked_ids.append(ranked[rank])
    merged = copy.deepcopy(results[0])
    merged["status"] = "retrieved_unverified" if context["items"] else "no_context"
    merged["ranked_child_ids"] = ranked_ids
    merged["context"] = context
    merged["flags"] = list(dict.fromkeys(
        flag for result in results for flag in result.get("flags", ())
    ))
    traces = [result.get("trace", {}) for result in results]
    merged["trace"] = {
        **merged.get("trace", {}),
        "total_ms": sum(trace.get("total_ms", 0.0) for trace in traces),
        "query_embeddings_computed": sum(trace.get("query_embeddings_computed", 0) for trace in traces),
        "passes": [stage for trace in traces for stage in trace.get("passes", ())],
    }
    return merged
