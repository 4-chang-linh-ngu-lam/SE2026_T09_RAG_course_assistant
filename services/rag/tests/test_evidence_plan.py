import json
import threading
import time

import pytest

from services.rag.packing.need_coverage import pack_need_coverage
from services.rag.retrieval.evidence import EvidencePlan, PlannedEvidenceRetriever
from services.rag.retrieval.multihop import (
    CallableMultiHopPlanner, GeneratorMultiHopPlanner, MultiHopDecision,
)
from services.rag.retrieval.retrieval import AccessChangedError, RetrievalConfig
from services.rag.search.retrieval_plan import SearchRequest


class Counter:
    identity = {"unit": "tokens", "name": "test-counter"}

    def count(self, text):
        return len(text.split())


def item(item_id, text):
    return {
        "id": item_id,
        "text": text,
        "child_ids": [item_id],
        "source_id": "source",
        "section_path": ["test"],
        "source_spans": [],
    }


def result(items, seeds=()):
    return {
        "status": "retrieved_unverified",
        "ranked_child_ids": [value["id"] for value in items],
        "context": {"items": items},
        "flags": [],
        "trace": {"passes": [{"primary_seeds": list(seeds)}]},
    }


def test_plan_preserves_original_fallback_and_marks_additional_needs_required():
    request = SearchRequest("Câu hỏi gốc")
    direct = EvidencePlan.from_decision(request, MultiHopDecision())
    assert [(need.need_id, need.required) for need in direct.needs] == [("original", True)]

    decomposed = EvidencePlan.from_decision(request, MultiHopDecision(
        mode="decompose", queries=("Nhánh một", "Nhánh hai"), requires_synthesis=True,
    ))
    assert [(need.need_id, need.required) for need in decomposed.needs] == [
        ("original", False), ("need-1", True), ("need-2", True),
    ]

    rewritten = EvidencePlan.from_decision(request, MultiHopDecision(
        mode="rewrite", queries=("Câu hỏi độc lập",),
    ))
    assert [(need.query, need.required) for need in rewritten.needs] == [
        ("Câu hỏi gốc", False), ("Câu hỏi độc lập", True),
    ]


def test_packing_reserves_primary_seed_for_every_required_need_within_budget():
    needs = EvidencePlan.from_decision(
        SearchRequest("gốc"),
        MultiHopDecision(mode="decompose", queries=("alpha", "beta")),
    ).needs
    results = [
        result([item("optional", "optional filler only")]),
        result([item("noise", "unrelated text"), item("alpha", "alpha evidence")], seeds=["alpha"]),
        result([item("beta", "beta evidence")], seeds=["beta"]),
    ]
    packed = pack_need_coverage(results, needs, counter=Counter(), max_tokens=6)
    assert [value["id"] for value in packed["items"]] == ["alpha", "beta"]
    assert packed["need_coverage"]["allocation_complete"] is True
    assert packed["need_coverage"]["unallocated_required_need_ids"] == []
    assert packed["budget_count"] == 6


def test_shared_evidence_covers_multiple_needs_without_duplicate_tokens():
    needs = EvidencePlan.from_decision(
        SearchRequest("gốc"), MultiHopDecision(mode="decompose", queries=("một", "hai")),
    ).needs
    results = [
        result([item("a", "shared evidence")]),
        result([item("b", "shared evidence")]),
        result([item("c", "shared evidence")]),
    ]
    packed = pack_need_coverage(results, needs, counter=Counter(), max_tokens=3)
    assert [value["id"] for value in packed["items"]] == ["b"]
    assert packed["need_coverage"]["allocated"] == {"need-1": "b", "need-2": "b"}


def test_budget_failure_is_explicit_and_never_claims_answerability():
    needs = EvidencePlan.from_decision(
        SearchRequest("gốc"), MultiHopDecision(mode="decompose", queries=("alpha",)),
    ).needs
    packed = pack_need_coverage(
        [result([item("optional", "optional")]), result([item("alpha", "too long")])],
        needs, counter=Counter(), max_tokens=1,
    )
    assert packed["items"] == []
    assert packed["need_coverage"]["allocation_complete"] is False
    assert packed["need_coverage"]["unallocated_required_need_ids"] == ["need-1"]
    assert packed["need_coverage"]["semantic_answerability_claimed"] is False


class Retriever:
    counter = Counter()
    identity = {"version": "test-retriever"}

    def __init__(self):
        self.config = RetrievalConfig()
        self.children = {name: {} for name in ("optional", "alpha", "beta", "final")}
        self.queries = []

    def retrieve(self, request, *, authorize):
        authorize()
        self.queries.append(request.query)
        child_id = {
            "gốc": "optional", "alpha": "alpha", "beta": "beta", "final": "final",
        }.get(request.query, "optional")
        text = "optional filler only" if child_id == "optional" else f"{child_id} evidence"
        value = item(child_id, text)
        return result([value], seeds=[child_id])


def test_planned_retriever_allocates_all_required_needs_before_original_fallback():
    planner = CallableMultiHopPlanner(lambda request: MultiHopDecision(
        mode="decompose", queries=("alpha", "beta"), requires_synthesis=True,
    ))
    retriever = Retriever()
    planned = PlannedEvidenceRetriever(retriever, planner, max_tokens=6)
    result_value = planned.retrieve(SearchRequest("gốc"), authorize=lambda: set(retriever.children))
    assert retriever.queries == ["gốc", "alpha", "beta"]
    assert [value["id"] for value in result_value["context"]["items"]] == ["alpha", "beta"]
    assert result_value["trace"]["evidence_plan"]["coverage"]["allocation_complete"] is True


def test_follow_up_adds_a_real_dependency_and_retrieves_the_new_need():
    planner = CallableMultiHopPlanner(
        lambda request: MultiHopDecision(
            mode="decompose", queries=("alpha",), requires_synthesis=True, continue_planning=True,
        ),
        follow_up=lambda request, evidence, prior_queries: MultiHopDecision(
            mode="decompose", queries=("final",), requires_synthesis=True,
        ),
    )
    retriever = Retriever()
    planned = PlannedEvidenceRetriever(retriever, planner, max_tokens=9)
    result_value = planned.retrieve(SearchRequest("gốc"), authorize=lambda: set(retriever.children))
    assert retriever.queries == ["gốc", "alpha", "final"]
    assert result_value["trace"]["evidence_plan"]["needs"][-1]["depends_on"] == ["original", "need-1"]
    assert result_value["trace"]["evidence_plan"]["follow_up"]["status"] == "complete"


def test_authorization_change_between_needs_discards_the_result():
    planner = CallableMultiHopPlanner(lambda request: MultiHopDecision(
        mode="decompose", queries=("alpha", "beta"),
    ))
    retriever = Retriever()
    planned = PlannedEvidenceRetriever(retriever, planner, max_tokens=6)
    calls = 0

    def authorize():
        nonlocal calls
        calls += 1
        return set(retriever.children) if calls <= 2 else set()

    with pytest.raises(AccessChangedError):
        planned.retrieve(SearchRequest("gốc"), authorize=authorize)


class PlannerGenerator:
    identity = {"version": "test-planner-generator"}

    def __init__(self):
        self.calls = []

    def generate(self, messages, schema):
        self.calls.append(messages)
        if "resolutions" in schema["properties"]:
            payload = json.loads(messages[1]["content"])
            return {"finish_reason": "stop", "text": json.dumps({
                "resolutions": [{"query": payload["question"], "answer": "Ý", "evidence_id": "x"}],
                "queries": ["Diện tích nước Ý là bao nhiêu?"], "query_uses": [[0]], "continue_planning": False,
            }, ensure_ascii=False)}
        return {"finish_reason": "stop", "text": json.dumps({
            "queries": ["Dino Zoff là người nước nào?"], "continue_planning": True,
        }, ensure_ascii=False)}


def test_always_plan_is_opt_in_and_can_cover_queries_missed_by_legacy_gate():
    request = SearchRequest("Quốc gia của Dino Zoff có diện tích bao nhiêu?")
    default_generator = PlannerGenerator()
    default = GeneratorMultiHopPlanner(default_generator)
    assert default.plan(request) == MultiHopDecision()
    assert default.plan_follow_up(request, [{"id": "x", "text": "Dino Zoff là cầu thủ Ý."}]) == MultiHopDecision()
    assert default_generator.calls == []

    generator = PlannerGenerator()
    planner = GeneratorMultiHopPlanner(generator, always_plan=True)
    decision = planner.plan(request)
    assert decision.mode == "decompose"
    assert decision.queries == ("Dino Zoff là người nước nào?",)
    assert decision.continue_planning is True
    assert planner.identity["always_plan"] is True
    assert len(generator.calls) == 1
    follow_up = planner.plan_follow_up(
        request, [{"id": "x", "text": "Dino Zoff là cầu thủ Ý."}], prior_queries=(request.query,),
    )
    assert follow_up.queries == ("Diện tích nước Ý là bao nhiêu?",)
    assert len(generator.calls) == 2


def test_always_plan_follows_evidence_even_when_initial_plan_stops_early():
    planner = CallableMultiHopPlanner(
        lambda request: MultiHopDecision(
            mode="decompose", queries=("alpha",), requires_synthesis=True,
        ),
        follow_up=lambda request, evidence, prior_queries: MultiHopDecision(
            mode="decompose", queries=("final",), requires_synthesis=True,
        ),
    )
    planner.always_plan = True
    retriever = Retriever()
    planned = PlannedEvidenceRetriever(retriever, planner, max_tokens=9)
    result_value = planned.retrieve(SearchRequest("gốc"), authorize=lambda: set(retriever.children))
    assert retriever.queries == ["gốc", "alpha", "final"]
    assert result_value["trace"]["evidence_plan"]["follow_up"]["reason"] == "always_plan"
    assert result_value["context"]["need_coverage"]["allocation_complete"] is True


def test_analyzer_rejects_resolution_not_present_in_cited_evidence():
    class InvalidGenerator(PlannerGenerator):
        def generate(self, messages, schema):
            self.calls.append(messages)
            payload = json.loads(messages[1]["content"])
            return {"finish_reason": "stop", "text": json.dumps({
                "resolutions": [{"query": payload["question"], "answer": "Pháp", "evidence_id": "x"}],
                "queries": ["Diện tích nước Pháp là bao nhiêu?"], "query_uses": [[0]], "continue_planning": False,
            }, ensure_ascii=False)}

    planner = GeneratorMultiHopPlanner(InvalidGenerator(), always_plan=True)
    with pytest.raises(ValueError, match="not present"):
        planner.plan_follow_up(
            SearchRequest("Quốc gia của Dino Zoff có diện tích bao nhiêu?"),
            [{"id": "x", "text": "Dino Zoff là cầu thủ Ý."}],
            prior_queries=("Quốc gia của Dino Zoff có diện tích bao nhiêu?",),
        )


def test_analyzer_query_uses_supports_aliases_and_newly_identified_needs():
    class AliasGenerator(PlannerGenerator):
        def generate(self, messages, schema):
            self.calls.append(messages)
            return {"finish_reason": "stop", "text": json.dumps({
                "resolutions": [{"query": "Người được gợi ý tên ban nhạc", "answer": "John Lennon", "evidence_id": "x"}],
                "queries": ["John Winston Ono Lennon sinh năm bao nhiêu?"],
                "query_uses": [[0]], "continue_planning": False,
            }, ensure_ascii=False)}

    planner = GeneratorMultiHopPlanner(AliasGenerator(), always_plan=True)
    decision = planner.plan_follow_up(
        SearchRequest("Người được gợi ý tên ban nhạc sinh năm bao nhiêu?"),
        [{"id": "x", "text": "John Winston Ono Lennon, thường gọi John Lennon, sinh năm 1940."}],
    )
    assert decision.queries == ("John Winston Ono Lennon sinh năm bao nhiêu?",)


def test_analyzer_rejects_invalid_query_resolution_index():
    class InvalidIndexGenerator(PlannerGenerator):
        def generate(self, messages, schema):
            self.calls.append(messages)
            return {"finish_reason": "stop", "text": json.dumps({
                "resolutions": [{"query": "Quốc tịch", "answer": "Ý", "evidence_id": "x"}],
                "queries": ["Diện tích nước Ý là bao nhiêu?"],
                "query_uses": [[1]], "continue_planning": False,
            }, ensure_ascii=False)}

    planner = GeneratorMultiHopPlanner(InvalidIndexGenerator(), always_plan=True)
    with pytest.raises(ValueError, match="invalid resolution index"):
        planner.plan_follow_up(
            SearchRequest("Quốc gia của Dino Zoff có diện tích bao nhiêu?"),
            [{"id": "x", "text": "Dino Zoff là cầu thủ Ý."}],
        )


def test_independent_needs_can_run_in_parallel_without_reordering_results():
    class ConcurrentRetriever(Retriever):
        def __init__(self):
            super().__init__()
            self.active = 0
            self.max_active = 0
            self.lock = threading.Lock()

        def retrieve(self, request, *, authorize):
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            time.sleep(0.03)
            try:
                return super().retrieve(request, authorize=authorize)
            finally:
                with self.lock:
                    self.active -= 1

    planner = CallableMultiHopPlanner(lambda request: MultiHopDecision(
        mode="decompose", queries=("alpha", "beta"), requires_synthesis=True,
    ))
    retriever = ConcurrentRetriever()
    planned = PlannedEvidenceRetriever(
        retriever, planner, max_tokens=6, max_concurrent_needs=2,
    )
    result_value = planned.retrieve(SearchRequest("gốc"), authorize=lambda: set(retriever.children))
    assert retriever.max_active == 2
    assert set(retriever.queries) == {"gốc", "alpha", "beta"}
    assert [value["id"] for value in result_value["context"]["items"]] == ["alpha", "beta"]
    assert planned.identity["max_concurrent_needs"] == 2

    sequential = ConcurrentRetriever()
    planned = PlannedEvidenceRetriever(sequential, planner, max_tokens=6)
    planned.retrieve(SearchRequest("gốc"), authorize=lambda: set(sequential.children))
    assert sequential.max_active == 1
    assert "max_concurrent_needs" not in planned.identity
