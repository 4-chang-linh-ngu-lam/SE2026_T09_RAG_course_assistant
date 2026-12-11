import json

import pytest

from services.rag.generation.lesson_quiz import (
    _scalar_conflict,
    assess_coverage,
    draft_lesson_quiz,
    propose_objectives,
)
from services.rag.retrieval.retrieval import AccessChangedError
from tools.rag.lesson_quiz_demo import (
    DEMO_EXCLUSION,
    DEMO_SCOPE,
    DEMO_SOURCE,
    DemoRetriever,
    ReplayGenerator,
)


def draft(retriever=None, generator=None, **overrides):
    options = {"taught": DEMO_SCOPE, "excluded": DEMO_EXCLUSION,
               "source_ids": frozenset({DEMO_SOURCE}), "authorize": lambda: {"delta"}}
    return draft_lesson_quiz(retriever or DemoRetriever(), generator or ReplayGenerator(),
                             **(options | overrides))


def test_same_source_can_contain_both_taught_and_excluded_content():
    result = draft()
    assert result["status"] == "draft"
    assert [question["id"] for question in result["questions"]] == [1]
    assert result["questions"][0]["source_id"] == DEMO_SOURCE
    assert {item["id"]: item["reason"] for item in result["rejected"]} == {
        2: "out_of_scope", 3: "unverified_quote",
    }


def test_missing_scope_and_missing_grant_skip_model():
    class NoInference:
        def generate(self, *_):
            pytest.fail("missing scope or evidence must stop before generation")

    assert draft(generator=NoInference(), taught=" ")["status"] == "needs_scope"
    assert draft(generator=NoInference(), authorize=set)["status"] == "insufficient_evidence"


def test_retrieval_excludes_authorized_but_unselected_source():
    class CheckScope(ReplayGenerator):
        def generate(self, messages, schema):
            payload = json.loads(messages[-1]["content"])
            assert {row["source_id"] for row in payload["evidence"]} == {DEMO_SOURCE}
            return super().generate(messages, schema)

    assert draft(generator=CheckScope(), authorize=lambda: {"delta", "other"})["status"] == "draft"


def test_missing_review_cannot_pass():
    class EmptyReviewer:
        def generate(self, _messages, schema):
            key = next(iter(schema["properties"]))
            return {"finish_reason": "stop", "text": json.dumps({key: []})}

    result = draft(reviewer=EmptyReviewer())
    assert result["status"] == "no_accepted_questions"
    assert result["questions"] == []
    assert sum(item["reason"] == "missing_review" for item in result["rejected"]) == 2


def test_revocation_while_review_is_running_discards_draft():
    allowed = {"delta"}

    class RevokingReviewer(ReplayGenerator):
        def generate(self, messages, schema):
            allowed.clear()
            return super().generate(messages, schema)

    with pytest.raises(AccessChangedError):
        draft(reviewer=RevokingReviewer(), authorize=allowed.copy)


def test_solver_cannot_see_the_proposed_answer_or_explanation():
    class InspectReview(ReplayGenerator):
        def generate(self, messages, schema):
            payload = json.loads(messages[-1]["content"])
            if "solutions" in schema["properties"]:
                assert all(set(row) == {"id", "question", "evidence_id"} for row in payload["questions"])
            else:
                assert len(payload["questions"]) == 1
                assert payload["questions"][0]["independently_derived_answer"]
                assert payload["questions"][0]["proposed_answer"]
            return super().generate(messages, schema)

    assert [row["id"] for row in draft(reviewer=InspectReview())["questions"]] == [1]


@pytest.mark.parametrize(("draft_answer", "solved_answer", "conflicts"), [
    ("20%", "0,25", True), ("25%", "0.25", False), ("3 V", "30 V", True),
    ("3 V", "3000 mV", False), ("−3", "-3.0", False), ("x = 2", "2", False),
])
def test_scalar_conflict_only_for_comparable_values(draft_answer, solved_answer, conflicts):
    assert _scalar_conflict(draft_answer, solved_answer) == conflicts
def test_missing_scope_does_not_call_planner():
    assert propose_objectives(None, " ") == {"status": "needs_scope", "objectives": []}


def test_two_questions_can_cover_only_one_of_two_objectives():
    class Alignment:
        def generate(self, messages, schema):
            data = json.loads(messages[-1]["content"])
            assert data["question"] in [q["question"] for q in questions]
            rows = [{"operation": "Determine the root count", "primary_skill": data["objectives"][1]}]
            return {"finish_reason": "stop", "text": json.dumps({"classification": rows})}

    questions = [{"id": 1, "question": "Δ dương có bao nhiêu nghiệm?"},
                 {"id": 2, "question": "Δ âm có bao nhiêu nghiệm?"}]
    rows = assess_coverage(Alignment(), ["Tính Δ", "Xét số nghiệm"], questions)
    assert [row["status"] for row in rows] == ["missing", "covered"]

