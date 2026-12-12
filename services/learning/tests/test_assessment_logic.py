from decimal import Decimal

import pytest
from pydantic import ValidationError

from learning_service.api import QuestionInput, _grade_objective, _public_content
from learning_service.config import Settings
from learning_service.workers import AiJobWorker


@pytest.mark.parametrize(
    ("kind", "key", "answer", "expected"),
    [
        ("SINGLE_CHOICE", {"value": "a"}, {"value": "a"}, Decimal(2)),
        ("SINGLE_CHOICE", {"value": "a"}, {"value": "b"}, Decimal(0)),
        (
            "MULTIPLE_CHOICE",
            {"selected_options": ["a", "b"]},
            {"selected_options": ["b", "a"]},
            Decimal(2),
        ),
        (
            "MULTIPLE_CHOICE",
            {"selected_options": ["a", "b"]},
            {"selected_options": ["a"]},
            Decimal(0),
        ),
        ("TRUE_FALSE", {"value": False}, {"value": False}, Decimal(2)),
        ("SHORT_ESSAY", None, {"text": "answer"}, Decimal(0)),
    ],
)
def test_objective_grading_requires_exact_answer(kind, key, answer, expected):
    assert _grade_objective(kind, key, answer, Decimal(2)) == expected


def test_question_input_requires_answer_key_or_essay_rubric():
    with pytest.raises(ValidationError):
        QuestionInput(type="SINGLE_CHOICE", content={}, max_score=1)
    with pytest.raises(ValidationError):
        QuestionInput(type="SHORT_ESSAY", content={}, answer_key={"value": "x"}, max_score=1)


def test_question_difficulty_accepts_only_accepted_optional_values():
    question = QuestionInput(
        type="SINGLE_CHOICE",
        content={"prompt": "2+2?", "options": [{"id": "a", "text": "4"}, {"id": "b", "text": "5"}]},
        answer_key={"value": "a"},
        difficulty="van_dung",
        max_score=1,
    )
    assert question.difficulty == "van_dung"
    with pytest.raises(ValidationError):
        QuestionInput(
            type="SINGLE_CHOICE",
            content={"prompt": "2+2?", "options": [{"id": "a", "text": "4"}, {"id": "b", "text": "5"}]},
            answer_key={"value": "a"},
            difficulty="easy",
            max_score=1,
        )


def test_true_false_question_snapshot_rejects_duplicate_statement_ids():
    with pytest.raises(ValidationError):
        QuestionInput(
            type="TRUE_FALSE",
            content={
                "prompt": "Đánh giá các mệnh đề.",
                "statements": [
                    {"id": "s1", "text": "Mệnh đề một."},
                    {"id": "s1", "text": "Mệnh đề lặp."},
                ],
            },
            answer_key={"value": {"s1": True}},
            max_score=1,
        )


def test_testing_mock_generation_is_explicit_and_marks_teacher_review():
    configuration = Settings(environment="testing", ai_mode="mock")
    worker = AiJobWorker(configuration)
    result = worker._run(
        "QUESTION_GENERATION",
        {
            "question_count": 2,
            "question_types": ["SINGLE_CHOICE", "SHORT_ESSAY"],
        },
    )
    assert len(result["questions"]) == 2
    assert result["review_required"] is True
    assert "answer_key" not in result["questions"][1]
    assert result["questions"][1]["rubric"]


def test_mock_ai_is_rejected_outside_testing():
    with pytest.raises(ValidationError):
        Settings(environment="development", ai_mode="mock")


def test_student_question_content_drops_embedded_answers_and_explanations():
    assert _public_content(
        {
            "prompt": "Prompt",
            "options": [{"text": "A", "is_correct": True}],
            "explanation": "hidden",
        }
    ) == {"prompt": "Prompt", "options": [{"text": "A"}]}


def test_objective_grading_does_not_coerce_boolean_and_integer_answers():
    assert _grade_objective("TRUE_FALSE", {"value": True}, {"value": 1}, Decimal(1)) == 0
