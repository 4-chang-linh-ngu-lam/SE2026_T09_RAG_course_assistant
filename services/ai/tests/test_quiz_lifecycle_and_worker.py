import asyncio
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

from app.background_worker import recover_stale_state, run_worker_cycle
from app.config import Settings
from app.main import create_app
from app.modules.learning_jobs.models import (
    LearningAIJob,
    LearningAIJobStatus,
    LearningAIJobType,
)
from app.modules.learning_jobs.worker import _learning_question, recover_stale_learning_jobs
from app.modules.quiz.models import JobStatus, QuizJob
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus, TutorMode
from app.runtime.executor import operation_heartbeat
from app.runtime.rag_runtime import RagRuntime


def test_public_quiz_export_routes_are_replaced_by_learning_owned_job_contract():
    app = create_app(Settings())
    paths = set(app.openapi()["paths"])

    assert "/internal/v1/question-generation-jobs" in paths
    assert "/internal/v1/grading-jobs" in paths
    assert not any("/quiz/" in path or path.endswith("/quiz") for path in paths)


def test_stale_tutor_quiz_and_learning_jobs_recover_with_their_existing_identity(sqlite_db):
    now = datetime.now(UTC)
    stale = now - timedelta(minutes=10)
    fresh = now - timedelta(seconds=5)
    owner_id, school_id, class_id = uuid4(), uuid4(), uuid4()
    stale_conversation, fresh_conversation = uuid4(), uuid4()
    stale_job, fresh_job, learning_job_id = uuid4(), uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                Conversation(
                    id=stale_conversation,
                    user_id=owner_id,
                    school_id=school_id,
                    class_id=class_id,
                    title="stale",
                    default_mode=TutorMode.QUICK_QA,
                ),
                Conversation(
                    id=fresh_conversation,
                    user_id=owner_id,
                    school_id=school_id,
                    class_id=class_id,
                    title="fresh",
                    default_mode=TutorMode.QUICK_QA,
                ),
                QuizJob(
                    id=stale_job,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=owner_id,
                    status=JobStatus.RUNNING,
                    spec_json={},
                    run_id=uuid4(),
                    updated_at=stale,
                ),
                QuizJob(
                    id=fresh_job,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=owner_id,
                    status=JobStatus.RUNNING,
                    spec_json={},
                    run_id=uuid4(),
                    updated_at=fresh,
                ),
                LearningAIJob(
                    id=learning_job_id,
                    local_job_id=uuid4(),
                    kind=LearningAIJobType.QUESTION_GENERATION,
                    status=LearningAIJobStatus.PROCESSING,
                    idempotency_key=f"test:{uuid4()}",
                    request_json={},
                    run_id=uuid4(),
                    heartbeat_at=stale,
                    next_action_at=stale,
                ),
            ]
        )
        session.add_all(
            [
                Message(
                    conversation_id=stale_conversation,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.STREAMING,
                    content="partial",
                    heartbeat_at=stale,
                ),
                Message(
                    conversation_id=fresh_conversation,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.STREAMING,
                    content="active",
                    heartbeat_at=fresh,
                ),
            ]
        )

    assert recover_stale_state(sqlite_db, stale_after_seconds=300) == {
        "stale_messages": 1,
        "recovered_jobs": 1,
    }
    assert recover_stale_learning_jobs(sqlite_db, stale_after_seconds=300) == 1
    with sqlite_db.SessionLocal() as session:
        assert session.get(QuizJob, stale_job).status == JobStatus.QUEUED
        assert session.get(QuizJob, stale_job).run_id is None
        assert session.get(QuizJob, fresh_job).status == JobStatus.RUNNING
        recovered = session.get(LearningAIJob, learning_job_id)
        assert recovered.status == LearningAIJobStatus.ACCEPTED
        assert recovered.run_id is None
        assert recovered.local_job_id is not None


def test_ai_question_mapping_preserves_source_and_requires_learning_review():
    document_id, version_id = uuid4(), uuid4()
    source_id = str(version_id)
    reference = {
        "document_id": str(document_id),
        "version_id": str(version_id),
        "index_ref": "generation-v5",
    }
    mapped = _learning_question(
        {
            "type": "single_choice",
            "stem": "Thực vật tạo chất hữu cơ bằng quá trình nào?",
            "correct_answer": "Quang hợp",
            "distractors": [
                {"text": "Hô hấp", "misconception": "nhầm quá trình"},
                {"text": "Thoát hơi nước", "misconception": "nhầm quá trình"},
            ],
            "explanation": "Ánh sáng được dùng để tổng hợp chất hữu cơ.",
            "evidence": [{"source_id": source_id, "source_spans": [[0, 15]]}],
        },
        {source_id: reference},
        seed=15,
        difficulty="hieu",
    )

    assert mapped["type"] == "SINGLE_CHOICE"
    assert mapped["source_refs"] == [reference]
    assert mapped["difficulty"] == "hieu"
    assert mapped["review_required"] is True
    assert mapped["answer_key"]["value"] in {
        option["id"] for option in mapped["content"]["options"]
    }


def test_ai_question_mapping_rejects_unsupported_types():
    import pytest

    with pytest.raises(ValueError, match="unsupported_learning_question_type"):
        _learning_question({"type": "essay"}, {}, seed=1, difficulty="hieu")


def test_learning_short_essay_mapping_has_rubric_but_no_answer_key():
    mapped = _learning_question(
        {
            "type": "short_essay",
            "stem": "Giải thích mối quan hệ giữa quãng đường và vận tốc.",
            "rubric": "Giáo viên xem xét giải thích dựa trên nội dung tài liệu.",
            "explanation": "",
            "evidence": [],
        },
        {},
        seed=4,
        difficulty="hieu",
    )

    assert mapped["type"] == "SHORT_ESSAY"
    assert mapped["answer_key"] is None
    assert mapped["rubric"] == {
        "text": "Giáo viên xem xét giải thích dựa trên nội dung tài liệu."
    }
    assert mapped["difficulty"] == "hieu"


def test_worker_idle_cycle_does_not_claim_or_export_legacy_jobs(sqlite_db):
    settings = Settings()
    runtime = RagRuntime(settings)

    result = asyncio.run(
        run_worker_cycle(
            sqlite_db,
            runtime,
            core=object(),
            document=object(),
            learning=object(),
            correlation_id=str(uuid4()),
        )
    )

    assert result["learning_jobs_completed"] == 0
    assert result["learning_jobs_failed"] == 0
    assert result["exports_sent"] == 0
    assert result["exports_blocked"] == 0


def test_operation_heartbeat_stops_when_lease_owner_is_gone():
    stopped = Event()
    pulses = []

    def refresh():
        pulses.append(True)
        if len(pulses) == 2:
            stopped.set()
            return False
        return True

    async def exercise():
        async with operation_heartbeat(0.03, refresh):
            assert await asyncio.to_thread(stopped.wait, 2)
            await asyncio.sleep(0.04)
        assert len(pulses) == 2

    asyncio.run(exercise())
