import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from learning_service.api import AnswerInput, practice_feedback, save_answer
from learning_service.core_clients import CorePrincipal
from learning_service.db import Base
from learning_service.models import (
    Assessment,
    AssessmentItem,
    AssessmentVersion,
    Attempt,
    AttemptAnswer,
    Question,
    QuestionVersion,
)


class CoreAuthorization:
    async def check(self, **kwargs):
        return True


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://", execution_options={"schema_translate_map": {"learning": None}}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def request():
    core = CoreAuthorization()
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(core_authorization_client=core)),
        state=SimpleNamespace(),
    )


def actor(user_id):
    return CorePrincipal(sub=user_id, roles=["STUDENT"], school_id=uuid4())


def practice_attempt(session):
    classroom_id, student_id, teacher_id = uuid4(), uuid4(), uuid4()
    question = Question(
        classroom_id=classroom_id,
        author_id=teacher_id,
        type="SINGLE_CHOICE",
        status="ACTIVE",
    )
    session.add(question)
    session.flush()
    question_version = QuestionVersion(
        question_id=question.id,
        version_number=1,
        content={
            "prompt": "Hai bằng mấy?",
            "options": [
                {"id": "a", "text": "2"},
                {"id": "b", "text": "3"},
            ],
            "explanation": "Phép cộng cơ bản.",
        },
        answer_key={"value": "a"},
        rubric=None,
        max_score=1,
    )
    session.add(question_version)
    session.flush()
    question.current_version_id = question_version.id
    assessment = Assessment(
        classroom_id=classroom_id,
        creator_id=student_id,
        type="PRACTICE",
        title="Luyện tập",
        status="PUBLISHED",
    )
    session.add(assessment)
    session.flush()
    version = AssessmentVersion(
        assessment_id=assessment.id,
        version_number=1,
        policy={"answer_visibility": "AFTER_ANSWER"},
        published_at=datetime.now(UTC),
    )
    session.add(version)
    session.flush()
    assessment.current_version_id = version.id
    item = AssessmentItem(
        assessment_version_id=version.id,
        question_version_id=question_version.id,
        position=0,
        max_score=1,
    )
    session.add(item)
    session.flush()
    attempt = Attempt(
        user_id=student_id,
        assignment_id=None,
        assessment_version_id=version.id,
        idempotency_key=f"practice:{uuid4()}",
        status="IN_PROGRESS",
        started_at=datetime.now(UTC),
        question_order=[str(item.id)],
        option_order={},
    )
    session.add(attempt)
    session.flush()
    answer = AttemptAnswer(
        attempt_id=attempt.id,
        assessment_item_id=item.id,
        answer={"value": "a"},
        revision=1,
    )
    session.add(answer)
    session.commit()
    return {
        "classroom_id": classroom_id,
        "student_id": student_id,
        "question": question,
        "assessment": assessment,
        "version": version,
        "question_version": question_version,
        "item": item,
        "attempt": attempt,
        "answer": answer,
    }


def add_unanswered_item(session, data, stored_answer=None):
    item = AssessmentItem(
        assessment_version_id=data["version"].id,
        question_version_id=data["question_version"].id,
        position=1,
        max_score=1,
    )
    session.add(item)
    session.flush()
    data["attempt"].question_order = [str(data["item"].id), str(item.id)]
    if stored_answer is not None:
        session.add(
            AttemptAnswer(
                attempt_id=data["attempt"].id,
                assessment_item_id=item.id,
                answer=stored_answer,
                revision=1,
            )
        )
    session.commit()
    return item


def true_false_practice_attempt(session):
    data = practice_attempt(session)
    statements = [
        {"id": "s1", "text": "Mệnh đề một."},
        {"id": "s2", "text": "Mệnh đề hai."},
        {"id": "s3", "text": "Mệnh đề ba."},
    ]
    key = {"s1": True, "s2": False, "s3": True}
    data["question"].type = "TRUE_FALSE"
    data["question_version"].content = {
        "prompt": "Chọn đúng hoặc sai.",
        "statements": statements,
        "explanation": "Giải thích theo từng mệnh đề.",
    }
    data["question_version"].answer_key = {"value": key}
    data["answer"].answer = {"value": key}
    session.commit()
    return data, key


def multiple_choice_practice_attempt(session):
    data = practice_attempt(session)
    options = [
        {"id": "a", "text": "Phương án một."},
        {"id": "b", "text": "Phương án hai."},
        {"id": "c", "text": "Phương án ba."},
    ]
    data["question"].type = "MULTIPLE_CHOICE"
    data["question_version"].content = {
        "prompt": "Chọn mọi phương án đúng.",
        "options": options,
    }
    data["question_version"].answer_key = {"selected_options": ["a", "b"]}
    data["answer"].answer = {"selected_options": ["a", "b"]}
    session.commit()
    return data


def short_essay_practice_attempt(session):
    data = practice_attempt(session)
    data["question"].type = "SHORT_ESSAY"
    data["question_version"].content = {"prompt": "Giải thích cách làm."}
    data["question_version"].answer_key = None
    data["question_version"].rubric = {"criteria": ["reasoning"]}
    data["answer"].answer = {"text": "Câu trả lời của học sinh."}
    session.commit()
    return data


@pytest.mark.parametrize(
    "stored_answer",
    [None, {}, {"value": "not-an-option"}],
    ids=["no-row", "empty-autosave", "invalid-autosave"],
)
def test_unanswered_practice_item_never_discloses_correct_answer(session, stored_answer):
    data = practice_attempt(session)
    session.delete(data["answer"])
    session.commit()
    unanswered = add_unanswered_item(session, data, stored_answer)

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )

    assert result["status"] == "IN_PROGRESS"
    item_result = next(item for item in result["items"] if item["item_id"] == str(unanswered.id))
    assert item_result["answer"] == stored_answer
    assert all(item["feedback"] is None for item in result["items"])
    assert all(item["correct_answer"] is None for item in result["items"])


def test_in_progress_partial_attempt_reveals_only_answered_item(session):
    data = practice_attempt(session)
    unanswered = add_unanswered_item(session, data, stored_answer={})

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )

    by_item = {item["item_id"]: item for item in result["items"]}
    assert result["status"] == "IN_PROGRESS"
    assert by_item[str(data["item"].id)]["correct_answer"] == {"value": "a"}
    assert by_item[str(unanswered.id)]["feedback"] is None
    assert by_item[str(unanswered.id)]["correct_answer"] is None


def test_submitted_attempt_retains_feedback_only_for_saved_responses(session):
    data = practice_attempt(session)
    unanswered = add_unanswered_item(session, data, stored_answer={})
    data["attempt"].status = "SUBMITTED"
    data["attempt"].submitted_at = datetime.now(UTC)
    session.commit()

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )

    by_item = {item["item_id"]: item for item in result["items"]}
    assert result["status"] == "SUBMITTED"
    assert by_item[str(data["item"].id)]["correct_answer"] == {"value": "a"}
    assert by_item[str(unanswered.id)]["feedback"] is None
    assert by_item[str(unanswered.id)]["correct_answer"] is None


def test_practice_feedback_denies_another_users_attempt(session):
    data = practice_attempt(session)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(practice_feedback(data["attempt"].id, request(), actor(uuid4()), session))

    assert denied.value.status_code == 403


def true_false_feedback(data, session):
    return asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )


def test_true_false_without_answer_row_does_not_reveal_key(session):
    data, _ = true_false_practice_attempt(session)
    session.delete(data["answer"])
    session.commit()

    result = true_false_feedback(data, session)

    assert result["items"][0]["feedback"] is None
    assert result["items"][0]["correct_answer"] is None
    assert "explanation" not in result["items"][0]["content"]
    assert "answer_key" not in result["items"][0]["content"]


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"value": {}},
        {"value": {"s1": True}},
        {"value": {"s1": True, "s2": False, "unknown": True}},
        {"value": {"s1": True, "s2": None, "s3": False}},
        {"value": {"s1": True, "s2": 1, "s3": False}},
    ],
    ids=["empty", "empty-values", "partial", "missing-and-unknown", "null-value", "wrong-type"],
)
def test_incomplete_or_invalid_true_false_response_does_not_reveal_key(session, response):
    data, _ = true_false_practice_attempt(session)
    data["answer"].answer = response
    session.commit()

    result = true_false_feedback(data, session)

    assert result["items"][0]["feedback"] is None
    assert result["items"][0]["correct_answer"] is None
    assert "explanation" not in result["items"][0]["content"]
    assert "answer_key" not in result["items"][0]["content"]


def test_partial_true_false_autosave_is_persisted_without_returning_feedback(session):
    data, _ = true_false_practice_attempt(session)
    partial = {"value": {"s1": True}}

    saved = asyncio.run(
        save_answer(
            data["attempt"].id,
            data["item"].id,
            AnswerInput(answer=partial, revision=1),
            request(),
            actor(data["student_id"]),
            session,
        )
    )
    feedback = true_false_feedback(data, session)

    assert saved["revision"] == 2
    assert "feedback" not in saved
    assert "explanation" not in saved
    assert feedback["items"][0]["answer"] == partial
    assert feedback["items"][0]["feedback"] is None
    assert feedback["items"][0]["correct_answer"] is None


def test_complete_practice_save_returns_conditional_feedback_for_live_adapter(session):
    data = practice_attempt(session)

    saved = asyncio.run(
        save_answer(
            data["attempt"].id,
            data["item"].id,
            AnswerInput(answer={"value": "b"}, revision=1),
            request(),
            actor(data["student_id"]),
            session,
        )
    )

    assert saved["revision"] == 2
    assert saved["feedback"] == {
        "correct": False,
        "score": "0",
        "explanation": "Phép cộng cơ bản.",
    }


@pytest.mark.parametrize(
    ("response", "is_correct"),
    [
        ({"value": {"s1": False, "s2": False, "s3": False}}, False),
        ({"value": {"s1": True, "s2": False, "s3": True}}, True),
    ],
    ids=["complete-incorrect", "complete-correct"],
)
def test_complete_true_false_response_gets_feedback_regardless_of_correctness(
    session, response, is_correct
):
    data, key = true_false_practice_attempt(session)
    data["answer"].answer = response
    session.commit()

    result = true_false_feedback(data, session)

    assert result["items"][0]["feedback"]["correct"] is is_correct
    assert result["items"][0]["correct_answer"] == {"value": key}


@pytest.mark.parametrize("complete", [False, True], ids=["incomplete", "complete"])
def test_submitted_true_false_feedback_follows_response_completeness(session, complete):
    data, key = true_false_practice_attempt(session)
    if not complete:
        data["answer"].answer = {"value": {"s1": True}}
    data["attempt"].status = "SUBMITTED"
    data["attempt"].submitted_at = datetime.now(UTC)
    session.commit()

    result = true_false_feedback(data, session)

    if complete:
        assert result["items"][0]["feedback"]["correct"] is True
        assert result["items"][0]["correct_answer"] == {"value": key}
    else:
        assert result["items"][0]["feedback"] is None
        assert result["items"][0]["correct_answer"] is None


@pytest.mark.parametrize(
    ("response", "expected_feedback"),
    [
        ({"selected_options": []}, None),
        ({"selected_options": ["unknown"]}, None),
        ({"selected_options": ["a"]}, False),
        ({"selected_options": ["a", "b"]}, True),
    ],
    ids=["empty", "unknown-option", "valid-incorrect-set", "valid-correct-set"],
)
def test_multiple_choice_feedback_requires_a_complete_valid_selection(
    session, response, expected_feedback
):
    data = multiple_choice_practice_attempt(session)
    data["answer"].answer = response
    session.commit()

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )
    item = result["items"][0]

    if expected_feedback is None:
        assert item["feedback"] is None
        assert item["correct_answer"] is None
    else:
        assert item["feedback"]["correct"] is expected_feedback
        assert item["correct_answer"] == {"selected_options": ["a", "b"]}


def test_single_choice_valid_incorrect_response_gets_feedback(session):
    data = practice_attempt(session)
    data["answer"].answer = {"value": "b"}
    session.commit()

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )

    assert result["items"][0]["feedback"]["correct"] is False
    assert result["items"][0]["correct_answer"] == {"value": "a"}


def test_short_essay_has_no_practice_answer_key_or_instant_objective_feedback(session):
    data = short_essay_practice_attempt(session)

    result = asyncio.run(
        practice_feedback(data["attempt"].id, request(), actor(data["student_id"]), session)
    )

    assert result["items"][0]["feedback"] is None
    assert result["items"][0]["correct_answer"] is None
