import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from learning_service.api import (
    assignment_submissions,
    attempt_grade_history,
    attempt_grading_detail,
    classroom_student_analytics,
    create_and_publish_assignment,
    get_assessment,
    get_result,
    list_classroom_assessments,
    list_practice_questions,
    own_assignment_attempts,
    practice_feedback,
    practice_history,
    publish_result,
    submit_attempt,
)
from learning_service.core_clients import CorePrincipal
from learning_service.db import Base
from learning_service.models import (
    Assessment,
    AssessmentItem,
    AssessmentVersion,
    Assignment,
    Attempt,
    AttemptAnswer,
    Grade,
    GradeHistory,
    OutboxEvent,
    Question,
    QuestionVersion,
)


class CoreAuthorization:
    def __init__(self, denied_actions=()):
        self.denied_actions = set(denied_actions)
        self.calls = []

    async def check(self, **kwargs):
        self.calls.append(kwargs)
        return kwargs["action"] not in self.denied_actions


@pytest.fixture
def session():
    engine = create_engine("sqlite://", execution_options={"schema_translate_map": {"learning": None}})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def request(core):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(core_authorization_client=core)),
        state=SimpleNamespace(),
    )


def user(role="STUDENT", user_id=None):
    return CorePrincipal(sub=user_id or uuid4(), roles=[role], school_id=uuid4())


def published_scored_assignment(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    data["attempt"].status = "PUBLISHED"
    data["attempt"].submitted_at = datetime.now(UTC)
    session.add(
        Grade(
            attempt_id=data["attempt"].id,
            assessment_item_id=data["item"].id,
            score=data["item"].max_score,
            feedback=None,
            graded_by=data["teacher_id"],
        )
    )
    session.commit()
    return data


def fixture(session, *, assessment_type="PRACTICE", with_assignment=False):
    classroom_id, student_id, teacher_id = uuid4(), uuid4(), uuid4()
    question = Question(classroom_id=classroom_id, author_id=teacher_id, type="SINGLE_CHOICE", status="ACTIVE")
    session.add(question)
    session.flush()
    version = QuestionVersion(
        question_id=question.id,
        version_number=1,
        content={"prompt": "Hai bằng mấy?", "options": [{"id": "a", "text": "2", "is_correct": True}, {"id": "b", "text": "3"}], "explanation": "Phép cộng cơ bản."},
        answer_key={"value": "a"},
        rubric={"private": "teacher only"},
        max_score=2,
    )
    session.add(version)
    session.flush()
    question.current_version_id = version.id
    assessment = Assessment(classroom_id=classroom_id, creator_id=teacher_id, type=assessment_type, title="Bài số học", status="PUBLISHED")
    session.add(assessment)
    session.flush()
    assessment_version = AssessmentVersion(assessment_id=assessment.id, version_number=1, policy={"attempt_scoring": "LATEST", "secret_internal": "do not expose"}, published_at=datetime.now(UTC), approved_by=teacher_id)
    session.add(assessment_version)
    session.flush()
    assessment.current_version_id = assessment_version.id
    item = AssessmentItem(assessment_version_id=assessment_version.id, question_version_id=version.id, position=0, max_score=2)
    session.add(item)
    session.flush()
    assignment = None
    if with_assignment:
        assignment = Assignment(assessment_version_id=assessment_version.id, classroom_id=classroom_id, due_at=datetime.now(UTC) + timedelta(hours=1), max_attempts=2, status="PUBLISHED")
        session.add(assignment)
        session.flush()
    attempt = Attempt(user_id=student_id, assignment_id=assignment.id if assignment else None, assessment_version_id=assessment_version.id, idempotency_key=f"test:{uuid4()}", status="SUBMITTED" if with_assignment else "IN_PROGRESS", started_at=datetime.now(UTC) - timedelta(minutes=1), submitted_at=datetime.now(UTC) if with_assignment else None, submission_reason="MANUAL" if with_assignment else None, expires_at=None, question_order=[str(item.id)], option_order={})
    session.add(attempt)
    session.flush()
    answer = AttemptAnswer(attempt_id=attempt.id, assessment_item_id=item.id, answer={"value": "a"}, revision=1)
    session.add(answer)
    session.flush()
    session.commit()
    return locals()


def test_assessment_read_models_require_assessment_management_and_keep_policy_allowlisted(session):
    data = fixture(session, assessment_type="ASSESSMENT")
    teacher = user("LECTURER", data["teacher_id"])
    req = request(CoreAuthorization())
    listing = asyncio.run(list_classroom_assessments(data["classroom_id"], req, teacher, session))
    assert listing["items"][0]["title"] == "Bài số học"
    assert "secret_internal" not in listing["items"][0]["policy"]
    detail = asyncio.run(get_assessment(data["assessment"].id, req, teacher, session))
    assert detail["current"]["items"][0]["question"]["answer_key"] == {"value": "a"}
    assert detail["current"]["items"][0]["question"]["rubric"] == {"private": "teacher only"}
    student = user("STUDENT", data["student_id"])
    with pytest.raises(HTTPException) as denied:
        asyncio.run(list_classroom_assessments(data["classroom_id"], request(CoreAuthorization({"ASSESSMENT_MANAGE"})), student, session))
    assert denied.value.status_code == 403


def test_practice_question_catalog_and_feedback_are_owner_scoped_and_strip_authoring_secrets(session):
    data = fixture(session)
    student = user("STUDENT", data["student_id"])
    req = request(CoreAuthorization())
    catalog = asyncio.run(list_practice_questions(data["classroom_id"], req, student, session))
    question = catalog["items"][0]
    assert question["id"] == str(data["question"].id)
    assert "answer_key" not in question and "rubric" not in question
    assert question["content"]["options"] == [{"id": "a", "text": "2"}, {"id": "b", "text": "3"}]
    feedback = asyncio.run(practice_feedback(data["attempt"].id, req, student, session))
    assert feedback["items"][0]["feedback"]["correct"] is True
    assert "answer_key" not in feedback["items"][0]
    peer = user("STUDENT")
    with pytest.raises(HTTPException) as denied:
        asyncio.run(practice_feedback(data["attempt"].id, req, peer, session))
    assert denied.value.status_code == 403


def test_assignment_attempt_history_is_student_owned_and_grading_views_are_staff_only(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    teacher = user("LECTURER", data["teacher_id"])
    student = user("STUDENT", data["student_id"])
    core = CoreAuthorization()
    mine = asyncio.run(own_assignment_attempts(data["assignment"].id, request(core), student, session))
    assert mine["items"][0]["id"] == str(data["attempt"].id)
    assert mine["items"][0]["status"] == "SUBMITTED"
    queue = asyncio.run(assignment_submissions(data["assignment"].id, request(core), teacher, session))
    assert queue["items"][0]["student_id"] == str(data["student_id"])
    detail = asyncio.run(attempt_grading_detail(data["attempt"].id, request(core), teacher, session))
    assert detail["items"][0]["answer"] == {"value": "a"}
    assert detail["items"][0]["question"]["rubric"] == {"private": "teacher only"}
    with pytest.raises(HTTPException) as denied_queue:
        asyncio.run(assignment_submissions(data["assignment"].id, request(CoreAuthorization({"GRADE_MANAGE"})), student, session))
    assert denied_queue.value.status_code == 403
    peer_attempts = asyncio.run(own_assignment_attempts(data["assignment"].id, request(core), user("STUDENT"), session))
    assert peer_attempts["items"] == []
    data["attempt"].status = "PUBLISHED"
    session.commit()
    history = asyncio.run(attempt_grade_history(data["attempt"].id, request(core), student, session))
    assert history["items"] == []


def test_attempt_grading_detail_reads_grade_history_rows(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    teacher = user("LECTURER", data["teacher_id"])
    reason = "Đã đối chiếu câu trả lời với đáp án đã lưu."
    changed_at = datetime.now(UTC)
    grade = Grade(
        attempt_id=data["attempt"].id,
        assessment_item_id=data["item"].id,
        score=1,
        feedback="Đáp án chính xác.",
        graded_by=teacher.sub,
    )
    session.add(grade)
    session.flush()
    session.add(
        GradeHistory(
            grade_id=grade.id,
            old_score=None,
            new_score=1,
            reason=reason,
            changed_by=teacher.sub,
            changed_at=changed_at,
        )
    )
    session.commit()

    detail = asyncio.run(
        attempt_grading_detail(data["attempt"].id, request(CoreAuthorization()), teacher, session)
    )

    assert detail["items"][0]["grade"]["history"][0]["reason"] == reason
    assert detail["pending_proposal"]["reason"] == reason
    assert detail["pending_proposal"]["proposed_by"] == str(teacher.sub)
    assert detail["grade_version"] == 1


def test_objective_submission_autogrades_and_can_be_published_with_runtime_autoflush_disabled(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    data["attempt"].status = "IN_PROGRESS"
    data["attempt"].submitted_at = None
    session.commit()
    session.autoflush = False

    student = user("STUDENT", data["student_id"])
    teacher = user("LECTURER", data["teacher_id"])
    submitted = asyncio.run(
        submit_attempt(data["attempt"].id, request(CoreAuthorization()), student, session)
    )
    assert submitted["status"] == "GRADED"

    published = asyncio.run(
        publish_result(data["attempt"].id, request(CoreAuthorization()), teacher, session)
    )
    assert published["status"] == "PUBLISHED"

    result = asyncio.run(
        get_result(data["attempt"].id, request(CoreAuthorization()), student, session)
    )
    assert result["released"] is True
    assert result["effective_grade"]["score"] == "10.00"
    assert result["effective_grade"]["at"] is not None


def test_publish_result_recovers_complete_pre_fix_grading_attempt_without_db_repair(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    teacher = user("LECTURER", data["teacher_id"])
    data["attempt"].status = "GRADING"
    session.add(
        Grade(
            attempt_id=data["attempt"].id,
            assessment_item_id=data["item"].id,
            score=1,
            feedback=None,
            graded_by=None,
            confirmed_at=datetime.now(UTC),
        )
    )
    session.commit()
    session.autoflush = False

    published = asyncio.run(
        publish_result(data["attempt"].id, request(CoreAuthorization()), teacher, session)
    )

    assert published["status"] == "PUBLISHED"
    assert data["attempt"].status == "PUBLISHED"


def test_publish_result_does_not_recover_incomplete_grading_attempt(session):
    data = fixture(session, assessment_type="ASSIGNMENT", with_assignment=True)
    teacher = user("LECTURER", data["teacher_id"])
    data["attempt"].status = "GRADING"
    session.commit()
    session.autoflush = False

    with pytest.raises(HTTPException) as incomplete:
        asyncio.run(
            publish_result(data["attempt"].id, request(CoreAuthorization()), teacher, session)
        )

    assert incomplete.value.status_code == 409
    assert data["attempt"].status == "GRADING"


def test_assignment_publish_is_atomic_and_idempotent(session):
    from learning_service.api import AssignmentPublishInput

    data = fixture(session, assessment_type="ASSESSMENT")
    data["assessment"].status = "PUBLISHED"
    data["version"].published_at = datetime.now(UTC)
    session.commit()
    actor = user("LECTURER", data["teacher_id"])
    payload = AssignmentPublishInput(assessment_id=data["assessment"].id, max_attempts=2, due_at=datetime.now(UTC) + timedelta(hours=1))
    req = request(CoreAuthorization())
    first = asyncio.run(create_and_publish_assignment(data["classroom_id"], payload, req, actor, session, idempotency_key="publish-op-1"))
    second = asyncio.run(create_and_publish_assignment(data["classroom_id"], payload, req, actor, session, idempotency_key="publish-op-1"))
    assert first["id"] == second["id"]
    assert first["status"] == "PUBLISHED"
    assert session.query(OutboxEvent).filter_by(event_type="learning.assignment_published").count() == 1
    changed = payload.model_copy(update={"max_attempts": 3})
    with pytest.raises(HTTPException) as conflict:
        asyncio.run(create_and_publish_assignment(data["classroom_id"], changed, req, actor, session, idempotency_key="publish-op-1"))
    assert conflict.value.status_code == 409


def test_assignment_schedule_normalizes_offsets_for_sqlite_and_postgres():
    from learning_service.api import AssignmentInput

    schedule = AssignmentInput(
        opens_at=datetime.fromisoformat("2026-12-01T10:00:00+07:00"),
        due_at=datetime.fromisoformat("2026-12-01T11:00:00+07:00"),
    )
    assert schedule.opens_at == datetime.fromisoformat("2026-12-01T03:00:00+00:00")
    assert schedule.due_at == datetime.fromisoformat("2026-12-01T04:00:00+00:00")


def test_practice_history_contains_only_actor_attempts_and_preserves_insufficient_topic_evidence(session):
    data = fixture(session)
    student = user("STUDENT", data["student_id"])
    result = asyncio.run(practice_history(data["classroom_id"], request(CoreAuthorization()), student, session))
    assert len(result["items"]) == 1
    assert result["items"][0]["question_ids"] == [str(data["question"].id)]
    peer = user("STUDENT")
    peer_result = asyncio.run(practice_history(data["classroom_id"], request(CoreAuthorization()), peer, session))
    assert peer_result["items"] == []


def test_teacher_student_analytics_requires_active_roster_and_is_class_scoped(session):
    data = published_scored_assignment(session)
    teacher = user("LECTURER", data["teacher_id"])
    core = CoreAuthorization()
    result = asyncio.run(
        classroom_student_analytics(
            data["classroom_id"],
            data["student_id"],
            request(core),
            user=teacher,
            session=session,
        )
    )

    assert result["user_id"] == str(data["student_id"])
    assert [row["attempt_id"] for row in result["evidence"]] == [str(data["attempt"].id)]
    assert [call["action"] for call in core.calls] == [
        "ANALYTICS_VIEW",
        "ASSIGNMENT_SUBMIT",
    ]
    assert core.calls[1]["user_id"] == data["student_id"]

    other_class = uuid4()
    isolated = asyncio.run(
        classroom_student_analytics(
            other_class,
            data["student_id"],
            request(CoreAuthorization()),
            user=teacher,
            session=session,
        )
    )
    assert isolated["classroom_id"] == str(other_class)
    assert isolated["evidence"] == []
    assert isolated["evidence_status"] == "INSUFFICIENT_DATA"


def test_teacher_cannot_read_student_analytics_without_active_core_roster(session):
    data = published_scored_assignment(session)
    teacher = user("LECTURER", data["teacher_id"])
    core = CoreAuthorization(denied_actions={"ASSIGNMENT_SUBMIT"})

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            classroom_student_analytics(
                data["classroom_id"],
                data["student_id"],
                request(core),
                user=teacher,
                session=session,
            )
        )

    assert denied.value.status_code == 403
    assert [call["action"] for call in core.calls] == [
        "ANALYTICS_VIEW",
        "ASSIGNMENT_SUBMIT",
    ]


def test_teacher_student_analytics_stops_when_class_scope_is_not_current(
    session, monkeypatch
):
    data = published_scored_assignment(session)
    teacher = user("LECTURER", data["teacher_id"])
    core = CoreAuthorization(denied_actions={"ANALYTICS_VIEW"})
    monkeypatch.setattr(
        "learning_service.api._student_analytics_read_model",
        lambda *_args, **_kwargs: pytest.fail("Class denial must precede Learning evidence reads"),
    )

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            classroom_student_analytics(
                data["classroom_id"],
                data["student_id"],
                request(core),
                user=teacher,
                session=session,
            )
        )

    assert denied.value.status_code == 403
    assert [call["action"] for call in core.calls] == ["ANALYTICS_VIEW"]


def test_student_analytics_route_is_self_only_and_admin_is_aggregate_only(session):
    data = published_scored_assignment(session)
    student = user("STUDENT", data["student_id"])
    core = CoreAuthorization()

    with pytest.raises(HTTPException) as denied_peer:
        asyncio.run(
            classroom_student_analytics(
                data["classroom_id"],
                uuid4(),
                request(core),
                user=student,
                session=session,
            )
        )
    assert denied_peer.value.status_code == 403
    assert core.calls == []

    own = asyncio.run(
        classroom_student_analytics(
            data["classroom_id"],
            student.sub,
            request(core),
            user=student,
            session=session,
        )
    )
    assert own["user_id"] == str(student.sub)
    assert [row["attempt_id"] for row in own["evidence"]] == [str(data["attempt"].id)]
    assert [call["action"] for call in core.calls] == ["ANALYTICS_VIEW"]

    admin = user("ADMIN")
    with pytest.raises(HTTPException) as denied_admin:
        asyncio.run(
            classroom_student_analytics(
                data["classroom_id"],
                data["student_id"],
                request(core),
                user=admin,
                session=session,
            )
        )
    assert denied_admin.value.status_code == 403
    assert [call["action"] for call in core.calls] == ["ANALYTICS_VIEW"]
