import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from learning_service.api import (
    PolicyCheck,
    assessment_policy_check,
    own_active_assessment_attempts,
)
from learning_service.core_clients import CoreClientUnavailable, CorePrincipal
from learning_service.db import Base
from learning_service.models import Assessment, AssessmentVersion, Assignment, Attempt


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://",
        execution_options={"schema_translate_map": {"learning": None}},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def add_attempt(
    session: Session,
    *,
    assessment_type="ASSESSMENT",
    expires_at=None,
    started_at=None,
    opens_at=None,
    due_at=None,
    allow_late=False,
    assignment_status="CLOSED",
    assessment_status="PUBLISHED",
    version_published=True,
):
    now = datetime.now(UTC)
    user_id, classroom_id = uuid4(), uuid4()
    assessment = Assessment(
        classroom_id=classroom_id,
        creator_id=uuid4(),
        type=assessment_type,
        title="Assessment",
        status=assessment_status,
    )
    session.add(assessment)
    session.flush()
    version = AssessmentVersion(
        assessment_id=assessment.id,
        version_number=1,
        policy={},
        published_at=now - timedelta(minutes=5) if version_published else None,
    )
    session.add(version)
    session.flush()
    assessment.current_version_id = version.id
    assignment = Assignment(
        assessment_version_id=version.id,
        classroom_id=classroom_id,
        opens_at=opens_at,
        due_at=due_at,
        max_attempts=1,
        allow_late_submission=allow_late,
        status=assignment_status,
    )
    session.add(assignment)
    session.flush()
    attempt = Attempt(
        user_id=user_id,
        assignment_id=assignment.id,
        assessment_version_id=version.id,
        idempotency_key=f"test:{uuid4()}",
        status="IN_PROGRESS",
        started_at=started_at or now - timedelta(minutes=1),
        expires_at=expires_at,
        question_order=[],
        option_order={},
    )
    session.add(attempt)
    session.flush()
    return user_id, classroom_id


class _CoreAuthorization:
    def __init__(self, allowed=True, error=None):
        self.allowed = allowed
        self.error = error
        self.actions = []

    async def check(self, **kwargs):
        self.actions.append(kwargs["action"])
        if self.error:
            raise self.error
        return self.allowed


async def check(session, user_id, classroom_id, core=None):
    core = core or _CoreAuthorization()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(core_authorization_client=core)),
        state=SimpleNamespace(),
    )
    return await assessment_policy_check(
        PolicyCheck(user_id=user_id, classroom_id=classroom_id, action="AI_TUTOR"),
        request=request,
        _service=object(),
        session=session,
    )


def test_d6_blocks_active_official_attempt_without_assignment_submit_check(session):
    user_id, classroom_id = add_attempt(session)

    decision = asyncio.run(check(session, user_id, classroom_id))

    assert decision == {"policy": "BLOCK", "reason": "OFFICIAL_ASSESSMENT_IN_PROGRESS"}


def test_d6_uses_server_time_to_allow_expired_attempt(session):
    user_id, classroom_id = add_attempt(
        session, expires_at=datetime.now(UTC) - timedelta(seconds=1)
    )

    decision = asyncio.run(check(session, user_id, classroom_id))

    assert decision == {"policy": "ALLOW", "reason": "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"assessment_type": "PRACTICE"},
        {"assessment_status": "DRAFT"},
        {"version_published": False},
        {"started_at": datetime.now(UTC) + timedelta(minutes=1)},
        {"opens_at": datetime.now(UTC) + timedelta(minutes=1)},
        {"due_at": datetime.now(UTC) - timedelta(minutes=1)},
    ],
)
def test_d6_allows_when_no_current_restricted_attempt_matches(session, overrides):
    user_id, classroom_id = add_attempt(session, **overrides)

    decision = asyncio.run(check(session, user_id, classroom_id))

    assert decision == {"policy": "ALLOW", "reason": "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS"}


def test_d6_keeps_blocking_closed_assignment_while_attempt_is_live(session):
    user_id, classroom_id = add_attempt(session, assignment_status="CLOSED")

    decision = asyncio.run(check(session, user_id, classroom_id))

    assert decision["policy"] == "BLOCK"


def test_d6_current_class_access_is_a_separate_fail_closed_gate(session):
    user_id, classroom_id = uuid4(), uuid4()
    core = _CoreAuthorization(allowed=False)

    decision = asyncio.run(check(session, user_id, classroom_id, core=core))

    assert core.actions == ["ASSIGNMENT_SUBMIT"]
    assert decision == {"policy": "BLOCK", "reason": "CURRENT_CLASS_ACCESS_UNVERIFIED"}


def test_d6_blocks_from_learning_attempt_even_if_core_access_cannot_be_checked(session):
    user_id, classroom_id = add_attempt(session)
    core = _CoreAuthorization(error=CoreClientUnavailable("Core unavailable"))

    decision = asyncio.run(check(session, user_id, classroom_id, core=core))

    assert core.actions == []
    assert decision == {"policy": "BLOCK", "reason": "OFFICIAL_ASSESSMENT_IN_PROGRESS"}


def test_public_active_assessment_read_model_is_owner_scoped_and_matches_d6_server_policy(session):
    user_id, classroom_id = add_attempt(session, assignment_status="CLOSED")
    # The route releases the DB read transaction before Core authorization; fixture data
    # must already be committed so the rollback does not discard the simulated attempt.
    session.commit()
    core = _CoreAuthorization()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(core_authorization_client=core)),
        state=SimpleNamespace(),
    )
    owner = CorePrincipal(sub=user_id, roles=["STUDENT"], school_id=uuid4())

    result = asyncio.run(own_active_assessment_attempts(classroom_id, request, owner, session))
    peer_result = asyncio.run(
        own_active_assessment_attempts(
            classroom_id,
            request,
            CorePrincipal(sub=uuid4(), roles=["STUDENT"], school_id=uuid4()),
            session,
        )
    )

    assert len(result["items"]) == 1
    assert result["items"][0]["attempt_id"]
    assert result["items"][0]["assessment_title"] == "Assessment"
    assert peer_result["items"] == []
    assert core.actions == ["ASSIGNMENT_SUBMIT", "ASSIGNMENT_SUBMIT"]
    assert "answer_key" not in result["items"][0]
