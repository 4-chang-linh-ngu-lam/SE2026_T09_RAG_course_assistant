import json
from typing import ClassVar

import pytest

from services.rag.generation.lesson_quiz import (
    _scalar_conflict,
    assess_coverage,
    draft_lesson_quiz,
    propose_objectives,
)
from services.rag.retrieval.retrieval import AccessChangedError

DEMO_SCOPE = "Tính biệt thức của phương trình bậc hai"
DEMO_EXCLUSION = "Công thức nghiệm"
DEMO_SOURCE = "lesson-delta"
_SOURCE_TEXT = "Biệt thức Δ = b² − 4ac. Khi Δ > 0, phương trình có hai nghiệm phân biệt."


class DemoRetriever:
    children: ClassVar[dict] = {"delta": {"id": "delta"}, "other": {"id": "other"}}

    def retrieve(self, request, *, authorize):
        allowed = authorize()
        rows = {
            "delta": {"id": "delta", "source_id": DEMO_SOURCE, "text": _SOURCE_TEXT},
            "other": {"id": "other", "source_id": "other-source", "text": "Unrelated source."},
        }
        return {
            "context": {
                "items": [
                    rows[child_id]
                    for child_id in sorted(allowed)
                    if child_id in rows
                    and (request.scope_source_ids is None or rows[child_id]["source_id"] in request.scope_source_ids)
                ]
            }
        }


class ReplayGenerator:
    def generate(self, messages, _schema):
        payload = json.loads(messages[-1]["content"])
        if "questions" in _schema["properties"]:
            rows = [
                {"question": "Với a=1, b=0, c=−1, hãy tính Δ.", "answer": "4",
                 "explanation": "Δ = 0² − 4·1·(−1) = 4.", "evidence_id": "delta",
                 "quote": "Biệt thức Δ = b² − 4ac."},
                {"question": "Hãy tìm hai nghiệm của phương trình.", "answer": "−1 và 1",
                 "explanation": "Giải theo công thức nghiệm.", "evidence_id": "delta",
                 "quote": "Biệt thức Δ = b² − 4ac."},
                {"question": "Tính Δ của một phương trình khác.", "answer": "0",
                 "explanation": "Áp dụng công thức.", "evidence_id": "delta",
                 "quote": "Trích dẫn không có trong tài liệu."},
            ]
            result = {"questions": rows}
        elif "solutions" in _schema["properties"]:
            result = {"solutions": [
                {"id": row["id"], "verdict": "solved" if row["id"] == 1 else "out_of_scope",
                 "answer": "4" if row["id"] == 1 else "", "reason": "Đã đối chiếu phạm vi và dữ kiện."}
                for row in payload["questions"]
            ]}
        elif "decisions" in _schema["properties"]:
            result = {"decisions": [
                {"id": row["id"], "verdict": "accepted", "reason": "Đáp án và lời giải phù hợp."}
                for row in payload["questions"]
            ]}
        else:
            result = {next(iter(_schema["properties"])): []}
        return {"finish_reason": "stop", "text": json.dumps(result, ensure_ascii=False)}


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
