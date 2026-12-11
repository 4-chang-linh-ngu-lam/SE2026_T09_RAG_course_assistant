from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass, replace
from threading import Lock

from ..packing.need_coverage import merge_need_results
from ..search.retrieval_plan import SearchRequest
from .multihop import MultiHopDecision
from .retrieval import AccessChangedError, authorize as validate_authorization


EVIDENCE_PLAN_VERSION = "idp-evidence-plan-1"
PLANNED_RETRIEVAL_VERSION = "idp-planned-evidence-retrieval-1"


@dataclass(frozen=True)
class EvidenceNeed:
    need_id: str
    query: str
    required: bool = True
    depends_on: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.need_id, str) or not self.need_id.strip() or len(self.need_id) > 64:
            raise ValueError("evidence need IDs must be nonempty strings of at most 64 characters")
        if not isinstance(self.query, str) or not self.query.strip() or len(self.query) > 8192:
            raise ValueError("evidence need queries must contain 1..8192 characters")
        if type(self.required) is not bool:
            raise ValueError("evidence need required must be bool")
        if (not isinstance(self.depends_on, tuple) or len(self.depends_on) > 8
                or any(not isinstance(value, str) or not value for value in self.depends_on)
                or len(set(self.depends_on)) != len(self.depends_on)):
            raise ValueError("evidence need dependencies must be unique IDs")


@dataclass(frozen=True)
class EvidencePlan:
    request: SearchRequest
    needs: tuple[EvidenceNeed, ...]
    decision: MultiHopDecision

    def __post_init__(self):
        if not isinstance(self.request, SearchRequest) or not isinstance(self.decision, MultiHopDecision):
            raise ValueError("an explicit search request and planner decision are required")
        if not isinstance(self.needs, tuple) or not 1 <= len(self.needs) <= 8:
            raise ValueError("an evidence plan requires 1..8 needs")
        if any(not isinstance(need, EvidenceNeed) for need in self.needs):
            raise ValueError("evidence needs must use EvidenceNeed")
        ids = [need.need_id for need in self.needs]
        if len(set(ids)) != len(ids):
            raise ValueError("evidence needs must have unique IDs")
        if not any(need.required for need in self.needs):
            raise ValueError("an evidence plan requires at least one required need")
        for need in self.needs:
            if need.need_id in need.depends_on or not set(need.depends_on) < set(ids):
                raise ValueError("evidence need dependencies must reference earlier distinct needs")
            positions = [ids.index(dependency) for dependency in need.depends_on]
            if positions and max(positions) >= ids.index(need.need_id):
                raise ValueError("evidence need dependencies must precede their dependent need")

    @classmethod
    def from_decision(cls, request, decision):
        if not isinstance(request, SearchRequest) or not isinstance(decision, MultiHopDecision):
            raise ValueError("SearchRequest and MultiHopDecision are required")
        original = request.query.strip()
        if decision.mode == "rewrite":
            needs = (
                EvidenceNeed("original", original, required=False),
                EvidenceNeed("need-1", decision.queries[0]),
            )
            return cls(request, needs, decision)
        needs = [EvidenceNeed("original", original, required=not decision.queries)]
        index = 1
        for query in decision.queries:
            if query.strip() == original:
                continue
            needs.append(EvidenceNeed(f"need-{index}", query.strip()))
            index += 1
        if not any(need.required for need in needs):
            needs[0] = replace(needs[0], required=True)
        return cls(request, tuple(needs), decision)

    def with_follow_up(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise ValueError("follow-up query must contain 1..512 characters")
        if query.strip() in {need.query for need in self.needs}:
            raise ValueError("follow-up query must be new")
        if len(self.needs) >= 8:
            raise ValueError("evidence plan query budget exhausted")
        need = EvidenceNeed(
            f"need-{len(self.needs)}", query.strip(),
            depends_on=tuple(need.need_id for need in self.needs),
        )
        return EvidencePlan(self.request, self.needs + (need,), self.decision)

    def trace(self):
        return {
            "version": EVIDENCE_PLAN_VERSION,
            "needs": [{
                "need_id": need.need_id,
                "query_sha256": hashlib.sha256(need.query.encode("utf-8")).hexdigest(),
                "required": need.required,
                "depends_on": list(need.depends_on),
            } for need in self.needs],
        }


class PlannedEvidenceRetriever:
    def __init__(self, retriever, planner, *, max_tokens=None, max_follow_up_rounds=3,
                 max_concurrent_needs=1):
        if not callable(getattr(retriever, "retrieve", None)):
            raise ValueError("a text retriever is required")
        if planner is not None and not callable(getattr(planner, "plan", None)):
            raise ValueError("a query planner is required")
        if max_tokens is None:
            max_tokens = retriever.config.context_tokens
        if type(max_tokens) is not int or max_tokens < 1:
            raise ValueError("max_tokens must be a positive integer")
        if type(max_follow_up_rounds) is not int or not 0 <= max_follow_up_rounds <= 3:
            raise ValueError("max_follow_up_rounds must be an integer in 0..3")
        if type(max_concurrent_needs) is not int or not 1 <= max_concurrent_needs <= 4:
            raise ValueError("max_concurrent_needs must be an integer in 1..4")
        self.retriever, self.planner = retriever, planner
        self.max_tokens, self.max_follow_up_rounds = max_tokens, max_follow_up_rounds
        self.max_concurrent_needs = max_concurrent_needs
        self._authorization_lock = Lock()
        self.counter = retriever.counter
        self.identity = {
            "version": PLANNED_RETRIEVAL_VERSION,
            "evidence_plan_version": EVIDENCE_PLAN_VERSION,
            "max_tokens": max_tokens,
            "max_follow_up_rounds": max_follow_up_rounds,
            "planner": copy.deepcopy(getattr(planner, "identity", None)),
            "retriever": copy.deepcopy(retriever.identity),
        }
        if max_concurrent_needs > 1:
            self.identity["max_concurrent_needs"] = max_concurrent_needs

    def _request_for(self, plan, need):
        if need.need_id == "original":
            return plan.request
        return replace(plan.request, query=need.query, facets=(), context_hint="")

    def retrieve(self, request, *, authorize):
        known = set(self.retriever.children)
        initial = validate_authorization(authorize, known)

        def current():
            with self._authorization_lock:
                value = validate_authorization(authorize, known)
                if value != initial:
                    raise AccessChangedError("authorization changed during evidence planning")
                return value

        planner_trace = {"status": "not_configured"}
        if self.planner is None:
            decision = MultiHopDecision()
        else:
            try:
                decision = self.planner.plan(request)
                if not isinstance(decision, MultiHopDecision):
                    raise ValueError("query planner must return MultiHopDecision")
                planner_trace = {"status": "planned", "mode": decision.mode}
            except (ValueError, RuntimeError, OSError) as error:
                decision = MultiHopDecision()
                planner_trace = {
                    "status": "planner_failed",
                    "error": error.safe() if callable(getattr(error, "safe", None)) else type(error).__name__,
                    "mode": "direct",
                }
        plan = EvidencePlan.from_decision(request, decision)

        def retrieve_need(need):
            current()
            result = self.retriever.retrieve(self._request_for(plan, need), authorize=current)
            result["trace"]["evidence_need_id"] = need.need_id
            return result

        if self.max_concurrent_needs > 1 and all(not need.depends_on for need in plan.needs):
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(
                    max_workers=min(self.max_concurrent_needs, len(plan.needs))) as executor:
                results = list(executor.map(retrieve_need, plan.needs))
        else:
            results = [retrieve_need(need) for need in plan.needs]
        follow_up_trace = {"status": "not_requested"}
        follow_up = getattr(self.planner, "plan_follow_up", None)
        always_plan = getattr(self.planner, "always_plan", False) is True
        if (decision.continue_planning or always_plan) and callable(follow_up):
            follow_up_trace = {
                "status": "running",
                "reason": "always_plan" if always_plan else "planner_requested",
                "rounds": [],
            }
            for round_index in range(self.max_follow_up_rounds):
                merged = merge_need_results(
                    results, plan.needs, counter=self.counter, max_tokens=self.max_tokens,
                )
                try:
                    follow_up_decision = follow_up(
                        request, merged["context"]["items"],
                        prior_queries=tuple(need.query for need in plan.needs),
                    )
                    if not isinstance(follow_up_decision, MultiHopDecision):
                        raise ValueError("follow-up planner must return MultiHopDecision")
                    query = next((value.strip() for value in follow_up_decision.queries
                                  if value.strip() and value.strip() not in {need.query for need in plan.needs}), None)
                    round_trace = {"round": round_index + 1, "query_added": query is not None}
                    follow_up_trace["rounds"].append(round_trace)
                    if query is None:
                        follow_up_trace["status"] = "complete"
                        break
                    plan = plan.with_follow_up(query)
                    need = plan.needs[-1]
                    current()
                    result = self.retriever.retrieve(self._request_for(plan, need), authorize=current)
                    result["trace"]["evidence_need_id"] = need.need_id
                    results.append(result)
                    if not follow_up_decision.continue_planning:
                        follow_up_trace["status"] = "complete"
                        break
                except (ValueError, RuntimeError, OSError) as error:
                    follow_up_trace["status"] = "planner_failed"
                    follow_up_trace["error"] = (
                        error.safe() if callable(getattr(error, "safe", None)) else type(error).__name__
                    )
                    break
            else:
                follow_up_trace["status"] = "budget_exhausted"
        merged = merge_need_results(results, plan.needs, counter=self.counter, max_tokens=self.max_tokens)
        current()
        merged["trace"]["evidence_plan"] = {
            **plan.trace(),
            "planner": planner_trace,
            "follow_up": follow_up_trace,
            "coverage": copy.deepcopy(merged["context"]["need_coverage"]),
        }
        return merged
