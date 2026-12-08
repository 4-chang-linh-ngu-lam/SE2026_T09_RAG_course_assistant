import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from learning_service.ai_client import AIClientUnavailable, AIJobPoll, AIJobState
from learning_service.api import (
    QuestionGenerationInput,
    approve_generated_questions,
    create_question_generation_job,
    question_data,
)
from learning_service.config import Settings
from learning_service.core_clients import CorePrincipal
from learning_service.db import Base
from learning_service.document_source_client import DocumentSourceReference
from learning_service.models import AIJob, Question, QuestionVersion
from learning_service.workers import AiJobWorker, recover_expired_leases


class CoreAuthorization:
    async def check(self, **kwargs):
        return True

    async def classroom_grade(self, _classroom_id, _user, _access_token, _correlation_id):
        return 8


class DocumentSource:
    def __init__(self, references, outcomes=None):
        self.references = tuple(references)
        self.outcomes = list(outcomes or [True])
        self.validation_calls = []

    async def active_scope(self, classroom_id, _correlation_id):
        return self.references

    async def validate_references(self, classroom_id, references, _correlation_id):
        self.validation_calls.append((classroom_id, tuple(references)))
        return self.outcomes.pop(0) if self.outcomes else True


@pytest.fixture
def session():
    engine = create_engine("sqlite://", execution_options={"schema_translate_map": {"learning": None}})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def request(configuration, document):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                configuration=configuration,
                core_authorization_client=CoreAuthorization(),
                document_source_client=document,
            )
        ),
        headers={"Authorization": "Bearer test-user-token"},
        state=SimpleNamespace(correlation_id=uuid4()),
    )


def source_reference():
    return DocumentSourceReference(document_id=uuid4(), version_id=uuid4(), index_ref="idx-v1")


def generation_input(version_id):
    return QuestionGenerationInput(
        question_count=2,
        question_types=["SINGLE_CHOICE"],
        difficulty="hieu",
        topic="linear equations",
        document_version_ids=[version_id],
    )


def test_question_generation_validates_document_scope_and_preserves_job_idempotency(session):
    classroom_id, teacher_id = uuid4(), uuid4()
    source = source_reference()
    document = DocumentSource([source])
    settings = Settings(environment="testing", ai_mode="mock")
    req = request(settings, document)
    body = generation_input(source.version_id)
    teacher = CorePrincipal(sub=teacher_id, roles=["LECTURER"], school_id=uuid4())

    first = asyncio.run(
        create_question_generation_job(
            classroom_id, body, req, teacher, session, idempotency_key="generation-op-1"
        )
    )
    replay = asyncio.run(
        create_question_generation_job(
            classroom_id, body, req, teacher, session, idempotency_key="generation-op-1"
        )
    )
    job = session.scalar(select(AIJob).where(AIJob.idempotency_key == "generation-op-1"))

    assert first["id"] == replay["id"] == str(job.id)
    assert job.request_payload["document_sources"] == [source.model_dump(mode="json")]
    assert len(document.validation_calls) == 2


def test_question_generation_rejects_revoked_source_without_creating_job(session):
    classroom_id, teacher_id = uuid4(), uuid4()
    source = source_reference()
    document = DocumentSource([source], outcomes=[False])
    settings = Settings(environment="testing", ai_mode="mock")
    teacher = CorePrincipal(sub=teacher_id, roles=["LECTURER"], school_id=uuid4())

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            create_question_generation_job(
                classroom_id,
                generation_input(source.version_id),
                request(settings, document),
                teacher,
                session,
                idempotency_key="generation-revoked",
            )
        )

    assert denied.value.status_code == 403
    assert session.scalar(select(AIJob.id)) is None


def test_generation_input_accepts_only_mapped_difficulty_and_supported_question_types():
    base = {
        "question_count": 1,
        "question_types": ["SINGLE_CHOICE"],
        "difficulty": "hieu",
        "topic": "Chương 1",
    }
    with pytest.raises(ValueError):
        QuestionGenerationInput.model_validate({**base, "difficulty": "easy"})
    essay = QuestionGenerationInput.model_validate(
        {**base, "question_types": ["SHORT_ESSAY"]}
    )
    assert essay.question_types == ["SHORT_ESSAY"]

    schema = QuestionGenerationInput.model_json_schema()
    assert schema["properties"]["difficulty"]["enum"] == ["biet", "hieu", "van_dung"]
    assert schema["properties"]["question_types"]["items"]["enum"] == [
        "SINGLE_CHOICE",
        "MULTIPLE_CHOICE",
        "TRUE_FALSE",
        "SHORT_ESSAY",
    ]


def test_short_essay_generation_gate_and_testing_worker_are_durable(session):
    classroom_id, teacher_id, school_id = uuid4(), uuid4(), uuid4()
    body = QuestionGenerationInput(
        question_count=1,
        question_types=["SHORT_ESSAY"],
        difficulty="hieu",
        topic="Hàm số bậc hai",
    )
    teacher = CorePrincipal(sub=teacher_id, roles=["LECTURER"], school_id=school_id)
    request_disabled = request(
        Settings(environment="testing", ai_mode="mock"), DocumentSource([])
    )

    with pytest.raises(HTTPException) as disabled:
        asyncio.run(
            create_question_generation_job(
                classroom_id,
                body,
                request_disabled,
                teacher,
                session,
                idempotency_key="essay-disabled",
            )
        )
    assert disabled.value.status_code == 503
    assert disabled.value.detail == "SHORT_ESSAY_GENERATION_DISABLED"
    assert session.scalar(select(AIJob.id)) is None

    request_enabled = request(
        Settings(
            environment="testing",
            ai_mode="mock",
            ai_short_essay_generation_enabled=True,
        ),
        DocumentSource([]),
    )
    created = asyncio.run(
        create_question_generation_job(
            classroom_id,
            body,
            request_enabled,
            teacher,
            session,
            idempotency_key="essay-enabled",
        )
    )
    job = session.scalar(select(AIJob).where(AIJob.id == UUID(created["id"])))
    assert job is not None and job.request_payload["question_types"] == ["SHORT_ESSAY"]

    worker = AiJobWorker(request_enabled.app.state.configuration)
    assert worker.execute_once(session)
    session.refresh(job)
    assert job.status == "SUCCEEDED"
    generated = job.result_payload["questions"][0]
    assert generated["type"] == "SHORT_ESSAY"
    assert "answer_key" not in generated or generated["answer_key"] is None
    assert generated["rubric"]


def test_generated_question_difficulty_persists_on_immutable_version(session):
    question = Question(
        classroom_id=uuid4(), author_id=uuid4(), type="SINGLE_CHOICE", status="DRAFT"
    )
    session.add(question)
    session.flush()
    version = QuestionVersion(
        question_id=question.id,
        version_number=1,
        content={"prompt": "p", "options": [{"id": "a", "text": "A"}, {"id": "b", "text": "B"}]},
        answer_key={"value": "a"},
        rubric=None,
        difficulty="van_dung",
        source_refs=[],
        max_score=1,
    )
    session.add(version)
    session.flush()

    persisted = session.get(QuestionVersion, version.id)
    assert persisted is not None
    assert question_data(question, persisted, reveal=False)["difficulty"] == "van_dung"


def test_teacher_approval_persists_generated_question_difficulty(session):
    classroom_id, teacher_id, school_id = uuid4(), uuid4(), uuid4()
    settings = Settings(environment="testing", ai_mode="mock")
    req = request(settings, DocumentSource([]))
    teacher = CorePrincipal(sub=teacher_id, roles=["LECTURER"], school_id=school_id)
    created = asyncio.run(
        create_question_generation_job(
            classroom_id,
            QuestionGenerationInput(
                question_count=1,
                question_types=["SINGLE_CHOICE"],
                difficulty="hieu",
                topic="linear equations",
            ),
            req,
            teacher,
            session,
            idempotency_key="difficulty-generation-1",
        )
    )
    job = session.scalar(select(AIJob).where(AIJob.id == UUID(created["id"])))
    assert job is not None
    job.status = "SUCCEEDED"
    job.result_payload = {
        "questions": [
            {
                "type": "SINGLE_CHOICE",
                "content": {
                    "prompt": "2+2?",
                    "options": [{"id": "a", "text": "4"}, {"id": "b", "text": "5"}],
                },
                "answer_key": {"value": "a"},
                "rubric": None,
                "source_refs": [],
                "difficulty": "hieu",
            }
        ],
        "review_required": True,
    }
    session.commit()

    approved = asyncio.run(
        approve_generated_questions(UUID(created["id"]), req, teacher, session)
    )
    question = session.get(Question, UUID(approved["question_ids"][0]))
    assert question is not None and question.status == "ACTIVE"
    version = session.scalar(
        select(QuestionVersion).where(QuestionVersion.question_id == question.id)
    )
    assert version is not None and version.difficulty == "hieu"


def test_http_ai_mode_accepts_generation_job_only_after_live_document_source_validation(session):
    classroom_id, teacher_id = uuid4(), uuid4()
    source = source_reference()
    document = DocumentSource([source])
    settings = Settings(
        environment="development",
        ai_mode="http",
        ai_api_url="http://ai:8400",
    )
    req = request(settings, document)
    teacher = CorePrincipal(sub=teacher_id, roles=["LECTURER"], school_id=uuid4())

    result = asyncio.run(
        create_question_generation_job(
            classroom_id,
            generation_input(source.version_id),
            req,
            teacher,
            session,
            idempotency_key="generation-http-contract",
        )
    )

    assert result["status"] == "PENDING"
    assert session.get(AIJob, UUID(result["id"])).request_payload["document_sources"] == [
        source.model_dump(mode="json")
    ]


@pytest.mark.parametrize("source_outcomes", [[True, True], [True, False]])
def test_worker_revalidates_question_sources_before_dispatch_and_before_persisting_result(
    session, source_outcomes
):
    classroom_id, teacher_id, job_id = uuid4(), uuid4(), uuid4()
    source = source_reference()
    document = DocumentSource([source], outcomes=source_outcomes)
    job = AIJob(
        id=job_id,
        type="QUESTION_GENERATION",
        status="PENDING",
        idempotency_key=str(job_id),
        request_payload={
            "classroom_id": str(classroom_id),
            "requested_by": str(teacher_id),
            "question_count": 1,
            "question_types": ["SINGLE_CHOICE"],
            "difficulty": "hieu",
            "topic": "linear equations",
            "document_version_ids": [str(source.version_id)],
            "document_sources": [source.model_dump(mode="json")],
        },
        next_action_at=datetime.now(UTC),
    )
    session.add(job)
    session.commit()
    worker = AiJobWorker(
        Settings(environment="testing", ai_mode="mock"),
        document_client=document,
    )

    assert worker.execute_once(session)
    session.refresh(job)

    assert len(document.validation_calls) == 2
    if source_outcomes[-1]:
        assert job.status == "SUCCEEDED"
        assert job.result_payload["review_required"] is True
    else:
        assert job.status == "FAILED"
        assert job.error_code == "DOCUMENT_SOURCE_REVOKED"
        assert job.result_payload is None


def test_learning_worker_persists_remote_identity_and_polls_it_before_success(session):
    class RemoteAI:
        def __init__(self):
            self.calls = []

        def submit_or_poll(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs["remote_job_id"] is None:
                return AIJobPoll("remote-qgen-1", AIJobState.ACCEPTED)
            return AIJobPoll(
                "remote-qgen-1",
                AIJobState.SUCCEEDED,
                result={"questions": [{"type": "SINGLE_CHOICE"}], "review_required": True},
            )

        def close(self):
            pass

    now = datetime.now(UTC)
    local_job_id = uuid4()
    payload = {
        "classroom_id": str(uuid4()),
        "requested_by": str(uuid4()),
        "question_count": 1,
        "question_types": ["SINGLE_CHOICE"],
        "document_sources": [],
    }
    job = AIJob(
        id=local_job_id,
        type="QUESTION_GENERATION",
        status="PENDING",
        idempotency_key=str(local_job_id),
        request_payload=payload,
        next_action_at=now,
    )
    session.add(job)
    session.commit()
    remote = RemoteAI()
    worker = AiJobWorker(
        Settings(environment="development", ai_mode="http", ai_api_url="http://ai:8400"),
        ai_client=remote,
    )

    assert worker.execute_once(session, now=now)
    session.refresh(job)
    assert job.status == "PENDING"
    assert job.ai_job_id == "remote-qgen-1"
    assert worker.execute_once(session, now=job.next_action_at)
    session.refresh(job)

    assert job.status == "SUCCEEDED"
    assert job.ai_job_id == "remote-qgen-1"
    assert [call["remote_job_id"] for call in remote.calls] == [None, "remote-qgen-1"]
    assert all(call["local_job_id"] == local_job_id for call in remote.calls)


def test_worker_unknown_submit_outcome_retries_same_local_job_id(session):
    class RemoteAI:
        def __init__(self):
            self.local_ids = []

        def submit_or_poll(self, **kwargs):
            self.local_ids.append(kwargs["local_job_id"])
            if len(self.local_ids) == 1:
                raise AIClientUnavailable("unknown submit outcome")
            return AIJobPoll("remote-qgen-recovered", AIJobState.ACCEPTED)

        def close(self):
            pass

    now = datetime.now(UTC)
    local_job_id = uuid4()
    job = AIJob(
        id=local_job_id,
        type="QUESTION_GENERATION",
        status="PENDING",
        idempotency_key=str(local_job_id),
        request_payload={"classroom_id": str(uuid4()), "document_sources": []},
        next_action_at=now,
    )
    session.add(job)
    session.commit()
    remote = RemoteAI()
    worker = AiJobWorker(
        Settings(environment="development", ai_mode="http", ai_api_url="http://ai:8400"),
        ai_client=remote,
    )

    assert worker.execute_once(session, now=now)
    session.refresh(job)
    assert job.status == "PENDING" and job.ai_job_id is None
    assert worker.execute_once(session, now=job.next_action_at)
    session.refresh(job)

    assert remote.local_ids == [local_job_id, local_job_id]
    assert job.ai_job_id == "remote-qgen-recovered"
    assert job.status == "PENDING"


def test_recover_expired_leases_requeues_only_expired_processing_jobs(session):
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)

    expired = AIJob(
        type="QUESTION_GENERATION",
        status="PROCESSING",
        idempotency_key="expired-processing",
        request_payload={},
        next_action_at=now - timedelta(minutes=2),
        lease_token=uuid4(),
        lease_until=now - timedelta(seconds=1),
    )
    active = AIJob(
        type="QUESTION_GENERATION",
        status="PROCESSING",
        idempotency_key="active-processing",
        request_payload={},
        next_action_at=now - timedelta(minutes=2),
        lease_token=uuid4(),
        lease_until=now + timedelta(seconds=1),
    )
    pending = AIJob(
        type="QUESTION_GENERATION",
        status="PENDING",
        idempotency_key="pending-job",
        request_payload={},
        next_action_at=now - timedelta(minutes=2),
        lease_token=None,
        lease_until=None,
    )
    failed = AIJob(
        type="QUESTION_GENERATION",
        status="FAILED",
        idempotency_key="failed-job",
        request_payload={},
        next_action_at=now - timedelta(minutes=2),
        lease_token=uuid4(),
        lease_until=now - timedelta(seconds=1),
    )
    session.add_all([expired, active, pending, failed])
    session.commit()

    assert recover_expired_leases(session, now=now) == 1

    for job in (expired, active, pending, failed):
        session.refresh(job)
    assert expired.status == "PENDING"
    assert expired.lease_token is None
    assert expired.lease_until is None
    assert expired.next_action_at.replace(tzinfo=UTC) == now
    assert active.status == "PROCESSING"
    assert active.lease_token is not None
    assert active.lease_until.replace(tzinfo=UTC) == now + timedelta(seconds=1)
    assert pending.status == "PENDING"
    assert failed.status == "FAILED"


def test_stale_worker_result_cannot_overwrite_job_with_new_lease(session, monkeypatch):
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    job = AIJob(
        type="QUESTION_GENERATION",
        status="PENDING",
        idempotency_key="stale-worker-result",
        request_payload={"question_types": ["SINGLE_CHOICE"], "document_sources": []},
        next_action_at=now,
    )
    session.add(job)
    session.commit()

    worker = AiJobWorker(Settings(environment="testing", ai_mode="mock"))
    new_lease = uuid4()
    new_result = {"owner": "new-worker"}

    def stale_result(*_args, **_kwargs):
        # Simulate a restarted worker taking ownership after the first lease expires.
        with Session(session.get_bind()) as replacement:
            assert recover_expired_leases(
                replacement, now=now + timedelta(seconds=31)
            ) == 1
            current = replacement.get(AIJob, job.id)
            assert current is not None and current.status == "PENDING"
            current.status = "PROCESSING"
            current.lease_token = new_lease
            current.lease_until = now + timedelta(seconds=61)
            current.result_payload = new_result
            replacement.commit()
        return {"questions": [{"type": "SINGLE_CHOICE"}], "review_required": True}

    monkeypatch.setattr(worker, "_run", stale_result)

    assert worker.execute_once(session, now=now)

    session.refresh(job)
    assert job.status == "PROCESSING"
    assert job.lease_token == new_lease
    assert job.lease_until.replace(tzinfo=UTC) == now + timedelta(seconds=61)
    assert job.result_payload == new_result
