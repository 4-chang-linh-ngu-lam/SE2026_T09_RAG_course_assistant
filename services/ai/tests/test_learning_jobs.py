import json
from types import SimpleNamespace
from typing import ClassVar
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.main import create_app
from app.modules.learning_jobs.models import LearningAIJob, LearningAIJobStatus
from app.modules.learning_jobs.router import _enqueue_quiz_job
from app.modules.learning_jobs.worker import process_next_learning_job
from app.modules.quiz.models import DraftStatus, JobStatus, QuizItemDraft, QuizJob
from app.runtime.rag_runtime import RagRuntime


def test_learning_question_job_is_durable_idempotent_and_source_scoped(
    service_auth, sqlite_db
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
    )
    app = create_app(settings)
    classroom_id, school_id, requested_by, document_id, version_id, local_job_id = (
        uuid4() for _ in range(6)
    )
    reference = {
        "document_id": str(document_id),
        "version_id": str(version_id),
        "index_ref": "index-v3",
    }

    def document_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"classroom_id": str(classroom_id), "documents": [reference]},
            )
        assert request.url.path == "/internal/v1/rag-scope/validate"
        body = json.loads(request.content)
        assert body == {"classroom_id": str(classroom_id), "documents": [reference]}
        return httpx.Response(200, json={"valid": True, "invalid_documents": []})

    payload = {
        "job_id": str(local_job_id),
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "grade_level": 8,
        "question_count": 3,
        "question_types": ["SINGLE_CHOICE"],
        "difficulty": "hieu",
        "topic": "Chương 1",
        "document_sources": [reference],
        "document_version_ids": [str(version_id)],
    }
    submit_headers = {
        "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    payload["difficulty"] = "hieu"
    with TestClient(app) as client:
        app.state.database = sqlite_db
        document_http = httpx.AsyncClient(transport=httpx.MockTransport(document_handler))
        from app.integrations.document_client import HttpDocumentClient

        app.state.document = HttpDocumentClient(document_http, settings)
        try:
            first = client.post(
                "/internal/v1/question-generation-jobs", json=payload, headers=submit_headers
            )
            assert first.status_code == 202
            remote_id = first.json()["ai_job_id"]
            again = client.post(
                "/internal/v1/question-generation-jobs", json=payload, headers=submit_headers
            )
            assert again.status_code == 202
            assert again.json()["ai_job_id"] == remote_id

            status_headers = {
                "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:status'})}"
            }
            status = client.get(
                f"/internal/v1/question-generation-jobs/{remote_id}", headers=status_headers
            )
            assert status.status_code == 200
            assert status.json() == {
                "ai_job_id": remote_id,
                "status": "ACCEPTED",
                "result": None,
                "error_code": None,
            }
            with sqlite_db.SessionLocal() as session:
                jobs = session.scalars(select(LearningAIJob)).all()
                quiz_jobs = session.scalars(select(QuizJob)).all()
            assert len(jobs) == 1
            assert len(quiz_jobs) == 1
            assert quiz_jobs[0].status == JobStatus.QUEUED

            conflict = client.post(
                "/internal/v1/question-generation-jobs",
                json={**payload, "topic": "Other topic"},
                headers=submit_headers,
            )
            assert conflict.status_code == 409
            wrong_caller = service_auth.token("document", {"ai:question-generation:submit"})
            assert (
                client.post(
                    "/internal/v1/question-generation-jobs",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {wrong_caller}",
                        "Idempotency-Key": str(local_job_id),
                    },
                ).status_code
                == 403
            )
        finally:
            client.portal.call(document_http.aclose)


def test_question_generation_gate_rejects_essay_before_durable_enqueue(
    service_auth, sqlite_db
):
    app = create_app(service_auth.settings(ai_database_url=None))
    local_job_id, classroom_id, school_id, requested_by = (uuid4() for _ in range(4))
    payload = {
        "job_id": str(local_job_id),
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "grade_level": 8,
        "question_count": 1,
        "question_types": ["SHORT_ESSAY"],
        "difficulty": "hieu",
        "topic": "Chương 1",
        "document_sources": [],
    }
    headers = {
        "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }

    with TestClient(app) as client:
        app.state.database = sqlite_db
        disabled_essay = client.post(
            "/internal/v1/question-generation-jobs", json=payload, headers=headers
        )
        unsupported_difficulty = client.post(
            "/internal/v1/question-generation-jobs",
            json={**payload, "question_types": ["SINGLE_CHOICE"], "difficulty": "easy"},
            headers=headers,
        )

    assert disabled_essay.status_code == 503
    assert unsupported_difficulty.status_code == 422
    with sqlite_db.SessionLocal() as session:
        assert session.scalars(select(LearningAIJob)).all() == []
        assert session.scalars(select(QuizJob)).all() == []


def test_enabled_essay_contract_queues_distinct_durable_rag_item(sqlite_db):
    local_job_id, classroom_id, school_id, requested_by, document_id, version_id = (
        uuid4() for _ in range(6)
    )
    payload = {
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "grade_level": 8,
        "question_count": 1,
        "question_types": ["SHORT_ESSAY"],
        "difficulty": "hieu",
        "topic": "Chương 1",
        "document_sources": [
            {
                "document_id": str(document_id),
                "version_id": str(version_id),
                "index_ref": "index-v1",
            }
        ],
    }
    row = LearningAIJob(
        local_job_id=local_job_id,
        kind="QUESTION_GENERATION",
        status=LearningAIJobStatus.ACCEPTED,
        idempotency_key=str(local_job_id),
        request_json=payload,
    )
    with sqlite_db.SessionLocal.begin() as session:
        session.add(row)
        session.flush()
        remote_id = row.id
        assert _enqueue_quiz_job(session, row, payload)

    with sqlite_db.SessionLocal() as session:
        child = session.get(QuizJob, remote_id)
        assert child is not None and child.status == JobStatus.QUEUED
        assert child.spec_json["matrix"] == [
            {"section": "Chương 1", "type": "short_essay", "level": "hieu", "count": 1}
        ]


def test_learning_grading_job_is_durable_and_requires_scoped_service_jwt(
    service_auth, sqlite_db
):
    app = create_app(service_auth.settings(ai_database_url=None))
    local_job_id, attempt_id, classroom_id, school_id, requested_by = (uuid4() for _ in range(5))
    essay_item_id = uuid4()
    answer = {"value": "Bài làm nộp"}
    payload = {
        "job_id": str(local_job_id),
        "attempt_id": str(attempt_id),
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "rubric": {"criteria": [{"name": "Lập luận", "max_score": "10"}]},
        "essay_item_ids": [str(essay_item_id)],
        "answers": {str(essay_item_id): answer},
        "essay_items": [
            {
                "item_id": str(essay_item_id),
                "content": {"prompt": "Giải thích câu trả lời."},
                "rubric": {"criteria": []},
                "max_score": "10",
                "answer": answer,
            }
        ],
        "document_sources": [],
    }
    headers = {
        "Authorization": f"Bearer {service_auth.token('learning', {'ai:grading:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post("/internal/v1/grading-jobs", json=payload, headers=headers)
        assert accepted.status_code == 202
        remote_id = accepted.json()["ai_job_id"]
        status_headers = {
            "Authorization": f"Bearer {service_auth.token('learning', {'ai:grading:status'})}"
        }
        status = client.get(f"/internal/v1/grading-jobs/{remote_id}", headers=status_headers)
        assert status.status_code == 200
        assert status.json()["status"] == LearningAIJobStatus.ACCEPTED.value
        assert status.json()["result"] is None


def test_question_generation_worker_returns_reviewable_drafts_only(
    service_auth, sqlite_db, monkeypatch
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
    )
    app = create_app(settings)
    classroom_id, school_id, requested_by, document_id, version_id, local_job_id = (
        uuid4() for _ in range(6)
    )
    reference = {
        "document_id": str(document_id),
        "version_id": str(version_id),
        "index_ref": "index-v5",
    }
    payload = {
        "job_id": str(local_job_id),
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "grade_level": 8,
        "question_count": 1,
        "question_types": ["SINGLE_CHOICE"],
        "difficulty": "hieu",
        "topic": "Chương 1",
        "document_sources": [reference],
        "document_version_ids": [str(version_id)],
    }
    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref="index-v5",
    )

    class Document:
        async def active_grants(self, _class_id, _school_id, _correlation_id, **_kwargs):
            return GrantSnapshot(class_id=classroom_id, school_id=school_id, grants=(grant,))

        async def validate_scope(self, _class_id, _grants, _correlation_id):
            return None

    class Unit:
        id: ClassVar = "unit-1"
        document_version_id: ClassVar = str(version_id)
        source_id: ClassVar = str(version_id)
        section_path: ClassVar = ["Chương 1"]

    import app.modules.quiz.service as quiz_service

    monkeypatch.setattr(quiz_service, "load_quiz_units", lambda *_args: [Unit()])
    monkeypatch.setattr(quiz_service, "section_matches", lambda *_args: True)
    monkeypatch.setattr(quiz_service, "fact_cache_key", lambda _unit: "cache-key")
    monkeypatch.setattr(quiz_service, "ensure_canonical_cache", lambda *_args: _empty_cache())
    monkeypatch.setattr(RagRuntime, "pipeline", lambda _runtime: object())
    monkeypatch.setattr(RagRuntime, "snapshot_quiz_facts", lambda _runtime, _keys: {})
    monkeypatch.setattr(RagRuntime, "update_quiz_facts", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        quiz_service,
        "run_job",
        lambda *_args, **_kwargs: {
            "drafts": [
                {
                    "slot_id": "slot-1",
                    "status": DraftStatus.PASSED.value,
                    "level": "hieu",
                    "type": "single_choice",
                    "ku_id": "unit-1",
                    "fact_ids": [],
                    "seed": 4,
                    "generation_records": [],
                    "item": {
                        "type": "single_choice",
                        "stem": "Cây sử dụng quá trình nào?",
                        "correct_answer": "Quang hợp",
                        "distractors": [
                            {"text": "Hô hấp", "misconception": "nhầm quá trình"},
                            {"text": "Thoát hơi nước", "misconception": "nhầm quá trình"},
                        ],
                        "explanation": "Quang hợp chuyển hóa ánh sáng.",
                        "evidence": [
                            {"source_id": str(version_id), "source_spans": [[0, 20]]}
                        ],
                    },
                }
            ]
        },
    )

    with TestClient(app) as client:
        app.state.database = sqlite_db
        app.state.document = Document()
        accepted = client.post(
            "/internal/v1/question-generation-jobs",
            json=payload,
            headers={
                "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:submit'})}",
                "Idempotency-Key": str(local_job_id),
            },
        )
        assert accepted.status_code == 202
        remote_id = UUID(accepted.json()["ai_job_id"])
        result = client.portal.call(
            process_next_learning_job,
            sqlite_db,
            app.state.runtime,
            app.state.core,
            app.state.document,
            str(uuid4()),
        )
        assert result["learning_jobs_completed"] == 1
        status = client.get(
            f"/internal/v1/question-generation-jobs/{remote_id}",
            headers={
                "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:status'})}"
            },
        )
        assert status.status_code == 200
        body = status.json()
        assert body["status"] == "SUCCEEDED"
        assert body["result"]["review_required"] is True
        question = body["result"]["questions"][0]
        assert question["type"] == "SINGLE_CHOICE"
        assert question["source_refs"] == [reference]
        assert question["answer_key"]["value"] in {
            option["id"] for option in question["content"]["options"]
        }
        assert len(question["content"]["options"]) == 3
        with sqlite_db.SessionLocal() as session:
            assert session.get(QuizJob, remote_id).status == JobStatus.COMPLETED
            assert session.scalars(
                select(QuizItemDraft).where(QuizItemDraft.quiz_job_id == remote_id)
            ).one().status == DraftStatus.PASSED


async def _empty_cache(*_args, **_kwargs):
    return {}


def test_essay_grading_worker_returns_suggestion_requiring_teacher_confirmation(
    service_auth, sqlite_db, monkeypatch
):
    settings = service_auth.settings(ai_database_url=None)
    app = create_app(settings)
    local_job_id, attempt_id, classroom_id, school_id, requested_by, essay_item_id = (
        uuid4() for _ in range(6)
    )
    answer = {"value": "Em giải thích theo định luật bảo toàn."}
    item = {
        "item_id": str(essay_item_id),
        "content": {"prompt": "Giải thích định luật."},
        "rubric": {"criteria": [{"name": "Lập luận"}]},
        "max_score": "10",
        "answer": answer,
    }
    payload = {
        "job_id": str(local_job_id),
        "attempt_id": str(attempt_id),
        "classroom_id": str(classroom_id),
        "school_id": str(school_id),
        "requested_by": str(requested_by),
        "rubric": {"criteria": [{"name": "Lập luận"}]},
        "essay_item_ids": [str(essay_item_id)],
        "answers": {str(essay_item_id): answer},
        "essay_items": [item],
        "document_sources": [],
    }

    class AdvisoryPipeline:
        def run(self, spec, task_input, evidence):
            value = {
                "teacher_confirmation_required": True,
                "suggestions": [
                    {
                        "item_id": str(essay_item_id),
                        "score": "8.5",
                        "feedback": "Lập luận đúng, cần bổ sung một bước giải thích.",
                    }
                ],
            }
            schema = spec.build_schema(task_input, evidence)
            assert schema["properties"]["teacher_confirmation_required"]["const"] is True
            return SimpleNamespace(ok=True, value=spec.validate(value, task_input, evidence))

    monkeypatch.setattr(RagRuntime, "pipeline", lambda _runtime: AdvisoryPipeline())
    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post(
            "/internal/v1/grading-jobs",
            json=payload,
            headers={
                "Authorization": f"Bearer {service_auth.token('learning', {'ai:grading:submit'})}",
                "Idempotency-Key": str(local_job_id),
            },
        )
        assert accepted.status_code == 202
        remote_id = accepted.json()["ai_job_id"]
        result = client.portal.call(
            process_next_learning_job,
            sqlite_db,
            app.state.runtime,
            app.state.core,
            app.state.document,
            str(uuid4()),
        )
        assert result["learning_jobs_completed"] == 1
        status = client.get(
            f"/internal/v1/grading-jobs/{remote_id}",
            headers={
                "Authorization": f"Bearer {service_auth.token('learning', {'ai:grading:status'})}"
            },
        )
        assert status.status_code == 200
        assert status.json()["status"] == "SUCCEEDED"
        assert status.json()["result"] == {
            "teacher_confirmation_required": True,
            "suggestions": [
                {
                    "item_id": str(essay_item_id),
                    "score": "8.5",
                    "feedback": "Lập luận đúng, cần bổ sung một bước giải thích.",
                }
            ],
        }
