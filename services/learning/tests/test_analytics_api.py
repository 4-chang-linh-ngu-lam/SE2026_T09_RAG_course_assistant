import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from app.common.db import utcnow
from app.common.errors import AppError
from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.modules.analytics.service import _window, recommendations
from app.modules.bank.models import Activity, ActivityKind, ActivityVersion, VersionStatus
from app.modules.practice.models import PracticeAnswer, PracticeAttempt, PracticeAttemptStatus


def test_teacher_analytics_uses_assigned_class_and_active_roster(world):
    path = f"/api/v1/classes/{world.core.class_id}/analytics"
    response = world.call("GET", path, world.primary).json()

    assert response["classroom_id"] == str(world.core.class_id)
    assert {row["id"] for row in response["students"]} == {
        str(world.student.id),
        str(world.other_student.id),
    }
    assert response["completion"] is None

    world.call("GET", f"/api/v1/classes/{world.core.other_class}/analytics", world.primary, expected=403)


def test_teacher_cannot_read_nonmember_student_analytics(world):
    path = f"/api/v1/classes/{world.core.class_id}/analytics/students/{world.admin.id}"

    world.call("GET", path, world.primary, expected=403)
    world.call(
        "GET",
        f"/api/v1/classes/{world.core.class_id}/analytics/students/{world.student.id}",
        world.student,
        expected=403,
    )


def test_student_analytics_is_own_history_only(world):
    path = f"/api/v1/classes/{world.core.class_id}/analytics/me"
    result = world.call("GET", path, world.student).json()

    assert result["user_id"] == str(world.student.id)
    assert result["classroom_id"] == str(world.core.class_id)
    assert "student_id" not in result
    world.call("GET", path, world.admin, expected=403)


def test_admin_school_analytics_returns_aggregate_only(world):
    result = world.call("GET", "/api/v1/analytics/school", world.admin).json()

    assert result["class_count"] == 2
    assert result["attempts"] == 0
    assert result["average_score_10"] is None
    assert "class_ids" not in result
    assert "students" not in result
    world.call("GET", "/api/v1/analytics/school", world.primary, expected=403)


def test_analytics_time_range_requires_timezone_and_order():
    with pytest.raises(AppError) as naive:
        _window(datetime(2026, 1, 1), None)
    assert naive.value.status_code == 422

    with pytest.raises(AppError) as inverted:
        _window(datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC))
    assert inverted.value.status_code == 422


def test_recommendations_count_distinct_questions_and_use_latest_completed_answer(world):
    now = utcnow()
    activity_id, version_id = uuid4(), uuid4()
    first_id, last_id = uuid4(), uuid4()
    questions = [{"id": f"q{index}", "topic": "Đại số", "points": 10} for index in range(1, 4)]
    with world.database.SessionLocal.begin() as session:
        session.add(
            Activity(
                id=activity_id,
                school_id=world.core.school_id,
                class_id=world.core.class_id,
                kind=ActivityKind.PRACTICE,
                title="Practice analytics",
                topic="Đại số",
                created_by=world.primary.id,
            )
        )
        session.add(
            ActivityVersion(
                id=version_id,
                activity_id=activity_id,
                version_number=1,
                status=VersionStatus.PUBLISHED,
                content_snapshot_json=questions,
                created_by=world.primary.id,
            )
        )
        for index, attempt_id in enumerate((first_id, last_id)):
            completed_at = now + timedelta(minutes=index)
            session.add(
                PracticeAttempt(
                    id=attempt_id,
                    school_id=world.core.school_id,
                    class_id=world.core.class_id,
                    activity_id=activity_id,
                    activity_version_id=version_id,
                    student_id=world.student.id,
                    attempt_number=index + 1,
                    status=PracticeAttemptStatus.COMPLETED,
                    started_at=now,
                    last_saved_at=now,
                    completed_at=completed_at,
                    correct_count=0,
                    total_count=3,
                    score_percentage=0,
                )
            )
        session.flush()
        for question_id in ("q1", "q2", "q3"):
            session.add(
                PracticeAnswer(
                    attempt_id=first_id,
                    question_id=question_id,
                    answer_json={"value": "A"},
                    is_checked=True,
                    is_correct=False,
                )
            )
        session.add(
            PracticeAnswer(
                attempt_id=last_id,
                question_id="q1",
                answer_json={"value": "A"},
                is_checked=True,
                is_correct=True,
            )
        )

    with world.database.SessionLocal() as session:
        result = recommendations(
            session,
            school_id=world.core.school_id,
            class_id=world.core.class_id,
            student_id=world.student.id,
            as_of=now + timedelta(minutes=2),
        )

    item = result["items"][0]
    assert item["distinct_question_count"] == 3
    assert item["score_percent"] == "33.33"
    assert item["action"] == "REVIEW"


def test_core_analytics_reads_use_user_bearer_and_paginate_class_list():
    school_id, class_id, student_id = uuid4(), uuid4(), uuid4()
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith(f"/classes/{class_id}/members"):
            return httpx.Response(200, json=[{
                "student_id": str(student_id),
                "student_display_name": "Student",
                "id": str(uuid4()),
                "class_id": str(class_id),
                "source": "AUTO",
                "status": "ACTIVE",
                "joined_at": "2026-12-01T00:00:00Z",
                "ended_at": None,
            }])
        cursor = request.url.params.get("cursor")
        class_row = {
            "id": str(uuid4()),
            "school_id": str(school_id),
            "academic_year_id": str(uuid4()),
            "semester_id": str(uuid4()),
            "course_id": str(uuid4()),
            "homeroom_class_id": None,
            "name": "Toán 9A",
            "grade_level": 9,
            "enrollment_mode": "AUTO",
            "status": "ACTIVE",
            "version": 1,
        }
        return httpx.Response(200, json={"items": [class_row], "next_cursor": None if cursor else "next"})

    async def run():
        user = CurrentUser(id=uuid4(), school_id=school_id, roles=("ADMIN",), status="ACTIVE")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            core = CoreClient(http, Settings(core_api_url="https://core.test", core_service_key="test-service-key"))
            members = await core.list_class_members(class_id, user, "user-token", "correlation")
            classes = await core.list_classes(user, "user-token", "correlation")
            return members, classes

    members, classes = asyncio.run(run())

    assert members[0].student_id == student_id
    assert members[0].status == "ACTIVE"
    assert len(classes) == 2
    assert [request.headers["authorization"] for request in requests] == [
        "Bearer user-token",
        "Bearer user-token",
        "Bearer user-token",
    ]
    assert requests[1].url.params["limit"] == "100"
    assert requests[2].url.params["cursor"] == "next"


def test_core_class_list_rejects_other_school_rows():
    school_id = uuid4()

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [{
            "id": str(uuid4()),
            "school_id": str(uuid4()),
            "academic_year_id": str(uuid4()),
            "semester_id": str(uuid4()),
            "course_id": str(uuid4()),
            "homeroom_class_id": None,
            "name": "Other school class",
            "grade_level": 9,
            "enrollment_mode": "AUTO",
            "status": "ACTIVE",
            "version": 1,
        }], "next_cursor": None})

    async def run():
        user = CurrentUser(id=uuid4(), school_id=school_id, roles=("ADMIN",), status="ACTIVE")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            core = CoreClient(http, Settings(core_api_url="https://core.test", core_service_key="test-service-key"))
            return await core.list_classes(user, "user-token", "correlation")

    with pytest.raises(AppError) as error:
        asyncio.run(run())
    assert error.value.status_code == 503
