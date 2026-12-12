import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from learning_service.api import (
    _recommendation_read_model,
    classroom_analytics,
    school_analytics,
)
from learning_service.core_clients import CoreClientUnavailable, CorePrincipal
from learning_service.db import Base
from learning_service.models import (
    Assessment,
    AssessmentItem,
    AssessmentVersion,
    Assignment,
    Attempt,
    Grade,
    GradeHistory,
    Question,
    QuestionVersion,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite://", execution_options={"schema_translate_map": {"learning": None}})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def principal(role, user_id=None, school_id=None):
    return CorePrincipal(sub=user_id or uuid4(), roles=[role], school_id=school_id or uuid4())


def request(core):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(core_authorization_client=core)),
        state=SimpleNamespace(correlation_id=uuid4()),
    )


def make_question(
    session, classroom_id, topic, *, question_id=None, version_number=1, max_score=Decimal(100)
):
    question_id = question_id or uuid4()
    question = session.get(Question, question_id)
    if question is None:
        question = Question(
            id=question_id,
            classroom_id=classroom_id,
            author_id=uuid4(),
            type="SINGLE_CHOICE",
            status="ACTIVE",
        )
        session.add(question)
        session.flush()
    version = QuestionVersion(
        question_id=question_id,
        version_number=version_number,
        content={"prompt": "Question", "topic": topic},
        answer_key={"value": "A"},
        rubric=None,
        max_score=Decimal(max_score),
    )
    session.add(version)
    session.flush()
    if question.current_version_id is None or version_number > 1:
        question.current_version_id = version.id
    return question, version


def make_attempt(session, classroom_id, *, kind, submitted_at, scored_questions, user_id=None):
    user_id = user_id or uuid4()
    assessment = Assessment(
        classroom_id=classroom_id,
        creator_id=uuid4(),
        type=kind,
        title="Synthetic analytics activity",
        status="PUBLISHED",
    )
    session.add(assessment)
    session.flush()
    version = AssessmentVersion(
        assessment_id=assessment.id,
        version_number=1,
        policy={"attempt_scoring": "LATEST"},
        published_at=submitted_at,
    )
    session.add(version)
    session.flush()

    assignment = None
    if kind != "PRACTICE":
        assignment = Assignment(
            assessment_version_id=version.id,
            classroom_id=classroom_id,
            max_attempts=3,
            status="PUBLISHED",
        )
        session.add(assignment)
        session.flush()

    item_ids = []
    grades = []
    for position, (question, question_version, score) in enumerate(scored_questions):
        item = AssessmentItem(
            assessment_version_id=version.id,
            question_version_id=question_version.id,
            position=position,
            max_score=question_version.max_score,
        )
        session.add(item)
        session.flush()
        item_ids.append(str(item.id))
        grades.append(
            Grade(
                attempt_id=None,
                assessment_item_id=item.id,
                score=Decimal(str(score)),
                feedback=None,
                graded_by=uuid4(),
                confirmed_at=submitted_at,
                published_at=submitted_at,
            )
        )

    attempt = Attempt(
        user_id=user_id,
        assignment_id=assignment.id if assignment else None,
        assessment_version_id=version.id,
        idempotency_key=f"analytics:{uuid4()}",
        status="GRADED" if kind == "PRACTICE" else "PUBLISHED",
        started_at=submitted_at - timedelta(minutes=1),
        submitted_at=submitted_at,
        expires_at=None,
        question_order=item_ids,
        option_order={},
    )
    session.add(attempt)
    session.flush()
    for grade in grades:
        grade.attempt_id = attempt.id
        session.add(grade)
    session.flush()
    return SimpleNamespace(
        user_id=user_id,
        classroom_id=classroom_id,
        assessment=assessment,
        version=version,
        assignment=assignment,
        attempt=attempt,
        grades=grades,
    )


def recommendation_items(session, now):
    first_attempt = session.query(Attempt).first()
    version = session.get(AssessmentVersion, first_attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    result = _recommendation_read_model(
        assessment.classroom_id, first_attempt.user_id, session, now
    )
    return {(item.topic, item.source_type): item for item in result["items"]}, result


@pytest.mark.parametrize(
    ("score", "max_score", "action"),
    [
        ("59.99", "100", "REVIEW"),
        ("599.96", "1000", "REVIEW"),
        ("60.00", "100", "REINFORCE"),
        ("80.00", "100", "REINFORCE"),
        ("800.01", "1000", "ADVANCED"),
        ("80.01", "100", "ADVANCED"),
    ],
)
def test_recommendation_threshold_boundaries_use_three_distinct_questions(
    session, score, max_score, action
):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    scored = []
    for _ in range(3):
        question, version = make_question(
            session, classroom_id, "Đại số", max_score=Decimal(max_score)
        )
        scored.append((question, version, Decimal(score)))
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=scored,
    )
    session.commit()

    items, result = recommendation_items(session, now)
    item = items[("Đại số", "PRACTICE")]

    assert result["window_days"] == 30
    assert item.distinct_question_count == 3
    assert item.evidence_status == "AVAILABLE"
    assert Decimal(item.score_percent) == Decimal(score) * Decimal(100) / Decimal(max_score)
    assert item.action == action


def test_recommendations_keep_practice_and_official_evidence_separate(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    questions = [make_question(session, classroom_id, "Hình học") for _ in range(3)]
    student_id = uuid4()
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(questions[0][0], questions[0][1], 100), (questions[1][0], questions[1][1], 100)],
        user_id=student_id,
    )
    make_attempt(
        session,
        classroom_id,
        kind="ASSIGNMENT",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(questions[2][0], questions[2][1], 100)],
        user_id=student_id,
    )
    session.commit()

    items, result = recommendation_items(session, now)

    assert result["evidence_status"] == "INSUFFICIENT_DATA"
    assert items[("Hình học", "PRACTICE")].distinct_question_count == 2
    assert items[("Hình học", "OFFICIAL")].distinct_question_count == 1
    assert all(item.action is None and item.score_percent is None for item in items.values())


def test_recommendations_do_not_count_repeated_question_versions_as_independent(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    question, first_version = make_question(session, classroom_id, "Phân số")
    _, second_version = make_question(
        session, classroom_id, "Phân số", question_id=question.id, version_number=2
    )
    _, third_version = make_question(
        session, classroom_id, "Phân số", question_id=question.id, version_number=3
    )
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=[
            (question, first_version, 100),
            (question, second_version, 100),
            (question, third_version, 100),
        ],
    )
    session.commit()

    items, result = recommendation_items(session, now)

    item = items[("Phân số", "PRACTICE")]
    assert item.distinct_question_count == 1
    assert item.evidence_status == "INSUFFICIENT_DATA"
    assert item.score_percent is None and item.action is None
    assert result["evidence_status"] == "INSUFFICIENT_DATA"


def test_recommendations_do_not_count_repeated_attempts_as_distinct_questions(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    student_id = uuid4()
    question, version = make_question(session, classroom_id, "Phương trình")
    first = make_question(session, classroom_id, "Phương trình")
    second = make_question(session, classroom_id, "Phương trình")
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=2),
        scored_questions=[(question, version, 0)],
        user_id=student_id,
    )
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(question, version, 100), (first[0], first[1], 100), (second[0], second[1], 100)],
        user_id=student_id,
    )
    unrelated_topic = [make_question(session, classroom_id, "Đại số") for _ in range(3)]
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(item[0], item[1], 90) for item in unrelated_topic],
        user_id=student_id,
    )
    session.commit()

    result = _recommendation_read_model(classroom_id, student_id, session, now)

    items = {row.topic: row for row in result["items"]}
    repeated = items["Phương trình"]
    independent = items["Đại số"]
    assert repeated.distinct_question_count == 3
    assert repeated.evidence_status == "AVAILABLE"
    assert Decimal(repeated.score_percent) == Decimal(100)
    assert repeated.action == "ADVANCED"
    assert independent.distinct_question_count == 3
    assert independent.evidence_status == "AVAILABLE"
    assert Decimal(independent.score_percent) == Decimal(90)
    assert independent.action == "ADVANCED"


@pytest.mark.parametrize("status", ["SUBMITTED", "GRADING"])
def test_recommendations_ignore_practice_without_final_scored_status(session, status):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    scored = []
    for _ in range(3):
        question, version = make_question(session, classroom_id, "Xác suất")
        scored.append((question, version, 100))
    activity = make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=scored,
    )
    activity.attempt.status = status
    session.commit()

    result = _recommendation_read_model(classroom_id, activity.user_id, session, now)

    assert result["items"] == []
    assert result["evidence_status"] == "INSUFFICIENT_DATA"


def test_recommendation_default_window_excludes_results_older_than_30_days(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    student_id = uuid4()
    recent = [make_question(session, classroom_id, "Tỉ lệ") for _ in range(2)]
    boundary = make_question(session, classroom_id, "Tỉ lệ")
    old = make_question(session, classroom_id, "Tỉ lệ")
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=30),
        scored_questions=[(boundary[0], boundary[1], 50)],
        user_id=student_id,
    )
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(q, v, 50) for q, v in recent],
        user_id=student_id,
    )
    make_attempt(
        session,
        classroom_id,
        kind="PRACTICE",
        submitted_at=now - timedelta(days=30, seconds=1),
        scored_questions=[(old[0], old[1], 0)],
        user_id=student_id,
    )
    session.commit()

    result = _recommendation_read_model(classroom_id, student_id, session, now)
    items = {(item.topic, item.source_type): item for item in result["items"]}

    assert result["window_days"] == 30
    assert items[("Tỉ lệ", "PRACTICE")].distinct_question_count == 3
    assert items[("Tỉ lệ", "PRACTICE")].evidence_status == "AVAILABLE"
    assert items[("Tỉ lệ", "PRACTICE")].action == "REVIEW"


def test_recommendation_uses_current_grade_after_correction_not_grade_history(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    scored = []
    for score in (80.01, 80.01, 80.01):
        question, version = make_question(session, classroom_id, "Hàm số")
        scored.append((question, version, score))
    activity = make_attempt(
        session,
        classroom_id,
        kind="ASSESSMENT",
        submitted_at=now - timedelta(days=1),
        scored_questions=scored,
    )
    activity.grades[0].score = Decimal("59.99")
    session.flush()
    activity.grades[0].score = Decimal("80.01")
    session.add(
        GradeHistory(
            grade_id=activity.grades[0].id,
            old_score=Decimal("59.99"),
            new_score=Decimal("80.01"),
            reason="Accepted grade correction",
            changed_by=uuid4(),
            changed_at=now,
        )
    )
    session.commit()

    items, _result = recommendation_items(session, now)

    assert items[("Hàm số", "OFFICIAL")].score_percent == "80.01"
    assert items[("Hàm số", "OFFICIAL")].action == "ADVANCED"


def test_school_analytics_returns_only_authorized_school_aggregate(session):
    now = datetime.now(UTC)
    school_class = uuid4()
    other_school_class = uuid4()
    question, version = make_question(session, school_class, "Số học")
    other_question, other_version = make_question(session, other_school_class, "Số học")
    school_data = make_attempt(
        session,
        school_class,
        kind="ASSIGNMENT",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(question, version, 100)],
    )
    make_attempt(
        session,
        other_school_class,
        kind="ASSIGNMENT",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(other_question, other_version, 0)],
    )
    session.commit()
    admin = principal("ADMIN")

    class Core:
        def __init__(self):
            self.calls = []

        async def school_class_ids(self, admin_user_id, school_id, correlation_id=None):
            self.calls.append((admin_user_id, school_id, correlation_id))
            return [school_class]

    core = Core()
    result = asyncio.run(school_analytics(request(core), user=admin, session=session))

    assert set(result.model_dump()) == {
        "as_of",
        "class_count",
        "attempts",
        "published_attempts",
        "average_score_10",
        "evidence_status",
    }
    assert result.class_count == 1
    assert result.attempts == result.published_attempts == 1
    assert Decimal(result.average_score_10) == 10
    assert result.evidence_status == "AVAILABLE"
    assert str(school_class) not in str(result.model_dump())
    assert str(other_school_class) not in str(result.model_dump())
    assert str(school_data.user_id) not in str(result.model_dump())
    assert core.calls[0][0] == admin.sub
    assert core.calls[0][1] == admin.school_id


def test_school_analytics_fails_closed_when_core_scope_cannot_be_verified(session):
    class Core:
        async def school_class_ids(self, *_args, **_kwargs):
            raise CoreClientUnavailable("Core unavailable")

    admin = principal("ADMIN")

    with pytest.raises(HTTPException) as unavailable:
        asyncio.run(school_analytics(request(Core()), user=admin, session=session))
    assert unavailable.value.status_code == 503

    with pytest.raises(HTTPException) as denied:
        asyncio.run(school_analytics(request(Core()), user=principal("LECTURER"), session=session))
    assert denied.value.status_code == 403


def test_classroom_analytics_keeps_existing_completion_and_evidence_fields(session):
    now = datetime.now(UTC)
    classroom_id = uuid4()
    question, version = make_question(session, classroom_id, "Số học")
    make_attempt(
        session,
        classroom_id,
        kind="ASSIGNMENT",
        submitted_at=now - timedelta(days=1),
        scored_questions=[(question, version, 100)],
    )
    session.commit()
    teacher = principal("LECTURER")

    class Core:
        async def check(self, **_kwargs):
            return True

    result = asyncio.run(classroom_analytics(classroom_id, request(Core()), teacher, session))

    assert result["attempts"] == result["published_attempts"] == 1
    assert result["completion"] is None
    assert result["completion_evidence"] == "ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE"
    assert result["evidence"] == "AVAILABLE"
