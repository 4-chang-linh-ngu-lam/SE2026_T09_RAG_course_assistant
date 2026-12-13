import asyncio
import json
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import jwt
from fastapi.testclient import TestClient
from rag.generation.contracts.schema_subset import check
from rag.generation.pipeline import TaskResult
from sqlalchemy import select

from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import HttpDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.main import create_app
from app.modules.quiz import service as quiz_service
from app.modules.quiz.models import DraftStatus, JobStatus, QuizItemDraft, QuizJob
from app.modules.tutor import generation
from app.modules.tutor.models import Message, MessageRole, TutorConfigRow

JWT_SECRET = "domain-remediation-ai-jwt-secret-01"
CORE_KEY = "core-key"
DOC_KEY = "doc-key"
LEARN_KEY = "learn-key"


def _token(user_id: UUID, roles: list[str]) -> str:
    return jwt.encode(
        {"sub": str(user_id), "roles": roles, "session_version": 1},
        JWT_SECRET,
        algorithm="HS256",
    )


def _sse_events(response) -> list[tuple[str, dict]]:
    events = []
    for frame in response.text.strip().split("\n\n"):
        lines = frame.splitlines()
        event_name = lines[0].split("event: ", 1)[1]
        data = json.loads(lines[1].split("data: ", 1)[1])
        events.append((event_name, data))
    return events


def _tutor_app(sqlite_db, tmp_path, *, lock_state: dict):
    school_id = uuid4()
    class_id = uuid4()
    student_id = uuid4()
    teacher_id = uuid4()
    doc_id = uuid4()
    version_id = uuid4()

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/v1/auth/introspect":
            body = json.loads(request.content)
            uid = jwt.decode(body["token"], JWT_SECRET, algorithms=["HS256"])["sub"]
            role = "LECTURER" if uid == str(teacher_id) else "STUDENT"
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {
                        "id": uid,
                        "school_id": str(school_id),
                        "roles": [role],
                        "status": "ACTIVE",
                    },
                },
            )
        if path == f"/api/v1/classes/{class_id}":
            return httpx.Response(
                200,
                json={
                    "id": str(class_id),
                    "school_id": str(school_id),
                    "status": "ACTIVE",
                    "grade_level": 8,
                    "teaching_role": "PRIMARY" if request.headers.get("authorization", "").endswith(_token(teacher_id, ["LECTURER"])[-6:]) else None,
                },
            )
        if path == f"/internal/v1/classes/{class_id}/access":
            return httpx.Response(
                200,
                json={
                    "allowed": True,
                    "class_id": str(class_id),
                    "user_id": request.url.params["user_id"],
                    "action": request.url.params["action"],
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": None,
                },
            )
        if path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            return httpx.Response(
                200,
                json={
                    "class_id": str(class_id),
                    "items": [
                        {
                            "document_id": str(doc_id),
                            "school_id": str(school_id),
                            "document_version_id": str(version_id),
                            "version_number": 1,
                            "source_id": str(version_id),
                            "title": "Vật lí 8",
                            "format": "PDF",
                            "serving_version_id": str(version_id),
                            "serving_version_number": 1,
                            "access_scope": "CLASS_GRANT",
                        }
                    ],
                },
            )
        if path.endswith("/locate"):
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "document_version_id": body["document_version_id"],
                    "source_id": body["source_id"],
                    "location": {"document_name": "Vật lí 8", "page": 1, "section": "Chương 1"},
                },
            )
        if path == "/internal/v1/assessment-lock":
            if lock_state.get("offline"):
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "user_id": str(student_id),
                    "school_id": str(school_id),
                    "active_official_assessment": bool(lock_state.get("locked")),
                    "active_assessment_id": lock_state.get("assessment_id"),
                    "active_assessment_title": lock_state.get("title"),
                },
            )
        return httpx.Response(404)

    settings = Settings(
        core_service_key=CORE_KEY,
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key=DOC_KEY,
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key=LEARN_KEY,
        learning_active_assessment_path="/internal/v1/assessment-lock",
        ai_index_root=tmp_path,
        ai_inline_quiz_execution=True,
    )
    app = create_app(settings)
    return app, upstream, school_id, class_id, student_id, str(version_id)


def test_d6_history_lock_and_title_metadata_and_fail_closed(sqlite_db, tmp_path, monkeypatch):
    lock_state: dict = {"locked": False, "assessment_id": None, "title": None, "offline": False}
    app, upstream, _school_id, class_id, student_id, _ver_id = _tutor_app(
        sqlite_db, tmp_path, lock_state=lock_state
    )
    hdrs = {"Authorization": f"Bearer {_token(student_id, ['STUDENT'])}"}

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, app.state.settings)
        app.state.document = HttpDocumentClient(http, app.state.settings)
        app.state.learning = HttpLearningClient(http, app.state.settings)
        try:
            monkeypatch.setattr(generation, "_retrieve", lambda *_a, **_kw: [])
            created = client.post(
                f"/api/v1/classes/{class_id}/tutor/conversations",
                headers=hdrs,
                json={"title": "Lịch sử ôn tập", "default_mode": "QUICK_QA"},
            )
            assert created.status_code == 201
            conv_id = created.json()["id"]
            msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

            assert client.get(msg_url, headers=hdrs).status_code == 200

            # Active official assessment locks BOTH sending new turns and reading history with title.
            ass_id = str(uuid4())
            lock_state.update(locked=True, assessment_id=ass_id, title="Kiểm tra giữa kỳ Vật lí 8")
            hist_locked = client.get(msg_url, headers=hdrs)
            assert hist_locked.status_code == 403
            assert hist_locked.json()["error"]["code"] == "ASSESSMENT_LOCK_ACTIVE"
            assert "Kiểm tra giữa kỳ Vật lí 8" in hist_locked.json()["error"]["message"]

            turn_locked = client.post(msg_url, headers=hdrs, json={"text": "Xin chào"})
            assert turn_locked.status_code == 403
            assert turn_locked.json()["error"]["code"] == "ASSESSMENT_LOCK_ACTIVE"

            # Learning down -> GET /messages fails closed with 503.
            lock_state["offline"] = True
            assert client.get(msg_url, headers=hdrs).status_code == 503
        finally:
            client.portal.call(http.aclose)


def test_gd06_quick_qa_always_guidance_only_and_reveal_requires_attempts(
    sqlite_db, tmp_path, monkeypatch
):
    lock_state: dict = {"locked": False, "offline": False}
    app, upstream, school_id, class_id, student_id, ver_id = _tutor_app(
        sqlite_db, tmp_path, lock_state=lock_state
    )
    hdrs = {"Authorization": f"Bearer {_token(student_id, ['STUDENT'])}"}
    calls: list[tuple[str, dict]] = []
    evidence = [
        {
            "id": "c1",
            "source_id": ver_id,
            "title": "Vật lí 8",
            "text": "Phương trình bậc nhất ax + b = 0 có nghiệm x = -b/a.",
            "sentences": [
                {"id": "S1.1", "text": "Phương trình bậc nhất ax + b = 0 có nghiệm x = -b/a."}
            ],
            "record": {
                "source_id": ver_id,
                "section_path": ["Chương 1"],
                "text": "Phương trình bậc nhất ax + b = 0 có nghiệm x = -b/a.",
                "source_spans": [{"start": 0, "end": 55}],
            },
        }
    ]
    partial_idx = 0

    def fake_run(spec, task, _ev, **_kw):
        nonlocal partial_idx
        calls.append((spec.name, task))
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": task["question"],
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
            )
        if spec.name == "qa.quick":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Chuyển vế rồi chia cho hệ số của x.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": ver_id,
                                    "quote": "Phương trình bậc nhất",
                                    "source_spans": [{"start": 0, "end": 20}],
                                }
                            ],
                        }
                    ],
                    "missing_parts": [],
                },
            )
        if spec.name == "qa.step_plan":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "version": "qa-step-plan-2",
                    "status": "planned",
                    "problem": task["problem"],
                    "final_answer": "x = 2",
                    "_ai_recent_turns": [],
                    "steps": [
                        {
                            "goal": "Tìm x",
                            "expected": "2",
                            "computation": "4 / 2",
                            "verified": True,
                            "value": 2.0,
                            "tolerance": 1e-6,
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": ver_id,
                                    "quote": "Phương trình bậc nhất",
                                    "source_spans": [{"start": 0, "end": 20}],
                                }
                            ],
                            "hints": [],
                        }
                    ],
                },
            )
        if spec.name == "qa.step_turn":
            if task.get("op") == "hint":
                return TaskResult(spec.name, spec.version, ok=True, value={"verdict": "hint", "reply": "Hãy chia hai vế cho 2."})
            partial_idx += 1
            reply = (
                "Em đã tách đúng hệ số, hãy rút gọn bước cuối."
                if partial_idx == 1
                else "Hướng biến đổi chính xác rồi, kiểm tra lại phép chia nhé."
            )
            return TaskResult(spec.name, spec.version, ok=True, value={"verdict": "partially_correct", "reply": reply})
        raise AssertionError(f"unexpected {spec.name}")

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            TutorConfigRow(
                class_id=class_id,
                school_id=school_id,
                allow_general_knowledge=True,
                hint_reveal_after=2,
                allow_solution_reveal=True,
                guidance_level="balanced",
                max_answer_words=220,
                updated_by=uuid4(),
            )
        )

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, app.state.settings)
        app.state.document = HttpDocumentClient(http, app.state.settings)
        app.state.learning = HttpLearningClient(http, app.state.settings)
        try:
            monkeypatch.setattr(generation, "_retrieve", lambda *_a, **_kw: evidence)
            monkeypatch.setattr(app.state.runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))

            # 1) Q1: Even when allow_solution_reveal=True, QUICK_QA concrete exercise keeps guidance_only=True
            c_qa = client.post(
                f"/api/v1/classes/{class_id}/tutor/conversations",
                headers=hdrs,
                json={"title": "Quick QA Exercise", "default_mode": "QUICK_QA"},
            ).json()["id"]
            qa_events = _sse_events(
                client.post(
                    f"/api/v1/tutor/conversations/{c_qa}/messages",
                    headers=hdrs,
                    json={"text": "Ví dụ: tìm x khi 2x = 4", "mode": "QUICK_QA"},
                )
            )
            assert qa_events[-1][1]["status"] == "COMPLETED"
            qa_call = next(payload for name, payload in calls if name == "qa.quick")
            assert qa_call["guidance_only"] is True

            # 2) GD-06: Skip inputs do not count; REVEAL blocked until valid_attempts >= hint_reveal_after (2)
            c_step = client.post(
                f"/api/v1/classes/{class_id}/tutor/conversations",
                headers=hdrs,
                json={"title": "Step Reveal Gate", "default_mode": "STEP_BY_STEP"},
            ).json()["id"]
            u_step = f"/api/v1/tutor/conversations/{c_step}/messages"
            start_ev = _sse_events(client.post(u_step, headers=hdrs, json={"text": "Giải giúp 2x = 4", "mode": "STEP_BY_STEP"}))
            assert start_ev[-1][1]["rendered"]["step"]["valid_attempts"] == 0
            assert start_ev[-1][1]["rendered"]["step"]["can_reveal_solution"] is False
            assert start_ev[-1][1]["rendered"]["step"]["attempts_until_reveal"] == 2

            # Skip input -> step_invalid_attempt, still 0 valid_attempts, REVEAL blocked
            skip_ev = _sse_events(client.post(u_step, headers=hdrs, json={"operation": "CHECK", "mode": "STEP_BY_STEP", "text": "không biết"}))
            assert skip_ev[-1][1]["rendered"]["step"]["valid_attempts"] == 0
            assert skip_ev[-1][1]["rendered"]["step"]["can_reveal_solution"] is False
            rev_early = _sse_events(client.post(u_step, headers=hdrs, json={"operation": "REVEAL", "mode": "STEP_BY_STEP"}))
            assert rev_early[-1][1]["status"] == "FAILED"

            # 2 meaningful partial checks -> unlocks can_reveal_solution=True
            p1 = _sse_events(client.post(u_step, headers=hdrs, json={"operation": "CHECK", "mode": "STEP_BY_STEP", "text": "chuyển 2 sang phải"}))
            assert p1[-1][1]["rendered"]["step"]["valid_attempts"] == 1
            assert p1[-1][1]["rendered"]["step"]["can_reveal_solution"] is False
            p2 = _sse_events(client.post(u_step, headers=hdrs, json={"operation": "CHECK", "mode": "STEP_BY_STEP", "text": "lấy 4 chia cho 2"}))
            assert p2[-1][1]["rendered"]["step"]["valid_attempts"] == 2
            assert p2[-1][1]["rendered"]["step"]["attempts_until_reveal"] == 0
            assert p2[-1][1]["rendered"]["step"]["can_reveal_solution"] is True

            rev_ok = _sse_events(client.post(u_step, headers=hdrs, json={"operation": "REVEAL", "mode": "STEP_BY_STEP"}))
            assert rev_ok[-1][1]["status"] == "COMPLETED"
            assert "x = 2" in rev_ok[-1][1]["rendered"]["claims"][0]["text"]
        finally:
            client.portal.call(http.aclose)


def test_gd02_allow_general_knowledge_zero_evidence_end_to_end(sqlite_db, tmp_path, monkeypatch):
    lock_state: dict = {"locked": False, "offline": False}
    app, upstream, school_id, class_id, student_id, _ver_id = _tutor_app(
        sqlite_db, tmp_path, lock_state=lock_state
    )
    hdrs = {"Authorization": f"Bearer {_token(student_id, ['STUDENT'])}"}

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            TutorConfigRow(
                class_id=class_id,
                school_id=school_id,
                allow_general_knowledge=True,
                hint_reveal_after=3,
                allow_solution_reveal=True,
                guidance_level="balanced",
                max_answer_words=220,
                updated_by=uuid4(),
            )
        )

    def run_with_schema(spec, task, ev, **_kw):
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": task["question"],
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
            )
        if spec.name == "qa.expand_query":
            return TaskResult(spec.name, spec.version, ok=True, value={"queries": []})
        raw = {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Định luật Ohm cho biết cường độ dòng điện tỉ lệ thuận với hiệu điện thế.",
                    "basis": "general",
                }
            ],
        }
        schema = spec.build_schema(task, ev)
        check(raw, schema)
        validated = spec.validate(raw, task, ev)
        return TaskResult(spec.name, spec.version, ok=True, value=validated)

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, app.state.settings)
        app.state.document = HttpDocumentClient(http, app.state.settings)
        app.state.learning = HttpLearningClient(http, app.state.settings)
        try:
            monkeypatch.setattr(generation, "_retrieve", lambda *_a, **_kw: [])
            monkeypatch.setattr(generation, "_retrieve_multi", lambda *_a, **_kw: [])
            monkeypatch.setattr(app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run_with_schema))
            conv_id = client.post(
                f"/api/v1/classes/{class_id}/tutor/conversations",
                headers=hdrs,
                json={"title": "General Knowledge", "default_mode": "QUICK_QA"},
            ).json()["id"]
            ev = _sse_events(
                client.post(
                    f"/api/v1/tutor/conversations/{conv_id}/messages",
                    headers=hdrs,
                    json={"text": "Định luật Ohm phát biểu như thế nào?", "mode": "QUICK_QA"},
                )
            )
            msg = ev[-1][1]
            assert msg["status"] == "COMPLETED"
            assert msg["rendered"]["status"] == "answered"
            assert msg["rendered"]["claims"][0]["basis"] == "general"
            assert msg["rendered"]["claims"][0]["label"] == "Kiến thức phổ thông chung (ngoài tài liệu lớp)"
            assert msg["rendered"]["claims"][0]["citations"] == []
            with sqlite_db.SessionLocal() as session:
                stored = session.scalars(
                    select(Message)
                    .where(Message.conversation_id == UUID(conv_id), Message.role == MessageRole.ASSISTANT)
                ).all()
                assert len(stored) == 1
                assert stored[0].knowledge_type == "GENERAL_KNOWLEDGE"
        finally:
            client.portal.call(http.aclose)


def test_p0_4_dedup_excludes_unreviewed_and_other_teacher_library_and_p0_7_parallel_form_export(
    sqlite_db, tmp_path, monkeypatch
):
    school_id, class_id = uuid4(), uuid4()
    teacher_a, teacher_b = uuid4(), uuid4()
    ver_shared, ver_private = uuid4(), uuid4()
    exported_papers: list[dict] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/v1/auth/introspect":
            tok = json.loads(request.content)["token"]
            uid = teacher_a if tok == "tok-a" else teacher_b
            return httpx.Response(
                200,
                json={"active": True, "user": {"id": str(uid), "school_id": str(school_id), "roles": ["LECTURER"], "status": "ACTIVE"}},
            )
        if path == f"/internal/v1/classes/{class_id}/access":
            return httpx.Response(
                200,
                json={
                    "allowed": True,
                    "class_id": str(class_id),
                    "user_id": request.url.params["user_id"],
                    "action": request.url.params["action"],
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": "PRIMARY",
                },
            )
        if path == f"/api/v1/classes/{class_id}":
            return httpx.Response(200, json={"id": str(class_id), "school_id": str(school_id), "status": "ACTIVE", "grade_level": 10, "teaching_role": "PRIMARY"})
        if path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            owner = request.url.params.get("owner_user_id")
            items = [
                {
                    "document_id": str(uuid4()),
                    "school_id": str(school_id),
                    "document_version_id": str(ver_shared),
                    "version_number": 1,
                    "source_id": str(ver_shared),
                    "title": "Shared Doc",
                    "format": "PDF",
                    "serving_version_id": str(ver_shared),
                    "serving_version_number": 1,
                    "access_scope": "CLASS_GRANT",
                }
            ]
            if owner == str(teacher_a):
                items.append(
                    {
                        "document_id": str(uuid4()),
                        "school_id": str(school_id),
                        "document_version_id": str(ver_private),
                        "version_number": 1,
                        "source_id": str(ver_private),
                        "title": "Private Lib",
                        "format": "PDF",
                        "serving_version_id": str(ver_private),
                        "serving_version_number": 1,
                        "access_scope": "TEACHER_LIBRARY",
                    }
                )
            return httpx.Response(200, json={"class_id": str(class_id), "items": items})
        if "exam-papers" in path:
            body = json.loads(request.content)
            exported_papers.append(body)
            return httpx.Response(
                201,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "idempotency_key": body["idempotency_key"],
                    "activity_id": str(uuid4()),
                    "version_id": str(uuid4()),
                    "target_kind": body["target_kind"],
                    "question_count": len(body["items"]),
                    "learning_item_ids": [str(uuid5(NAMESPACE_URL, f"item:{i}")) for i in range(len(body["items"]))],
                },
            )
        return httpx.Response(404)

    job_shared_old, job_private_old, job_target = uuid4(), uuid4(), uuid4()
    job_multi_form = uuid4()
    draft_passed, draft_accepted_shared, draft_accepted_private = uuid4(), uuid4(), uuid4()
    f1_draft, f2_draft = uuid4(), uuid4()
    base_item = {
        "type": "single_choice",
        "stem": "Câu hỏi chuẩn?",
        "correct_answer": "A",
        "distractors": [{"text": "B", "misconception": "m1"}, {"text": "C", "misconception": "m2"}],
        "explanation": "Vì A.",
    }
    ev_shared = [{"source_id": str(ver_shared), "quote": "q", "source_spans": [[0, 1]]}]
    ev_private = [{"source_id": str(ver_private), "quote": "q", "source_spans": [[0, 1]]}]

    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                QuizJob(
                    id=job_shared_old,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_a,
                    status=JobStatus.COMPLETED,
                    spec_json={"class_id": str(class_id), "purpose": "PRACTICE", "grade": 10, "subject": "Lý", "language": "vi", "scope": [{"document_version_id": str(ver_shared), "section_paths": []}], "matrix": [{"section": "C1", "type": "single_choice", "level": "biet", "count": 2}]},
                    total_items=2,
                    completed_items=2,
                ),
                QuizJob(
                    id=job_private_old,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_a,
                    status=JobStatus.COMPLETED,
                    spec_json={"class_id": str(class_id), "purpose": "PRACTICE", "grade": 10, "subject": "Lý", "language": "vi", "scope": [{"document_version_id": str(ver_private), "section_paths": []}], "matrix": [{"section": "C1", "type": "single_choice", "level": "biet", "count": 1}]},
                    total_items=1,
                    completed_items=1,
                ),
                QuizJob(
                    id=job_target,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_b,
                    status=JobStatus.QUEUED,
                    spec_json={"class_id": str(class_id), "purpose": "PRACTICE", "grade": 10, "subject": "Lý", "language": "vi", "scope": [{"document_version_id": str(ver_shared), "section_paths": []}], "matrix": [{"section": "C1", "type": "single_choice", "level": "biet", "count": 1}]},
                    total_items=1,
                    completed_items=0,
                ),
                QuizItemDraft(
                    id=draft_passed,
                    quiz_job_id=job_shared_old,
                    slot_id="r0-0",
                    status=DraftStatus.PASSED,
                    level="biet",
                    item_json={**base_item, "stem": "UNREVIEWED PASSED ITEM?", "evidence": ev_shared},
                    seed=1,
                ),
                QuizItemDraft(
                    id=draft_accepted_shared,
                    quiz_job_id=job_shared_old,
                    slot_id="r0-1",
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "stem": "ACCEPTED SHARED ITEM?", "evidence": ev_shared},
                    seed=2,
                ),
                QuizItemDraft(
                    id=draft_accepted_private,
                    quiz_job_id=job_private_old,
                    slot_id="r0-0",
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "stem": "SECRET TEACHER LIBRARY ITEM?", "evidence": ev_private},
                    seed=3,
                ),
                QuizJob(
                    id=job_multi_form,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_a,
                    status=JobStatus.COMPLETED,
                    job_mode="THPT_EXAM",
                    spec_json={"class_id": str(class_id), "purpose": "ASSESSMENT_DRAFT", "grade": 10, "subject": "Lý", "language": "vi", "scope": [{"document_version_id": str(ver_shared), "section_paths": []}], "matrix": [{"section": "C1", "type": "single_choice", "level": "biet", "count": 1}]},
                    total_items=2,
                    completed_items=2,
                ),
                QuizItemDraft(
                    id=f1_draft,
                    quiz_job_id=job_multi_form,
                    slot_id="r0-0-f1",
                    slot_meta_json={"form_index": 1, "row_index": 0},
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "stem": "Câu hỏi Đề 1?", "evidence": ev_shared},
                    seed=10,
                ),
                QuizItemDraft(
                    id=f2_draft,
                    quiz_job_id=job_multi_form,
                    slot_id="r0-0-f2",
                    slot_meta_json={"form_index": 2, "row_index": 0},
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "stem": "Câu hỏi Đề 2?", "evidence": ev_shared},
                    seed=11,
                ),
            ]
        )

    settings = Settings(
        core_service_key="core-key",
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-key",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key="learn-key",
        ai_index_root=tmp_path,
    )
    app = create_app(settings)
    captured_bank: list[list[tuple[str, str]]] = []
    hdr_a = {"Authorization": "Bearer tok-a"}

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, settings)
        app.state.document = HttpDocumentClient(http, settings)
        app.state.learning = HttpLearningClient(http, settings)
        try:
            # 1) P0-4 worker bank_texts filtering
            async def _fake_cache(*_a, **_kw):
                return {}

            monkeypatch.setattr(quiz_service, "ensure_canonical_cache", _fake_cache)
            monkeypatch.setattr(quiz_service, "load_quiz_units", lambda *_a, **_kw: [])
            monkeypatch.setattr(quiz_service, "_match_matrix_rows", lambda *_a, **_kw: ({}, []))

            def fake_run_job(_pipe, _spec, _units, **kwargs):
                captured_bank.append(list(kwargs.get("bank_texts") or []))
                return {"drafts": [], "shortages": [], "exam_critic": None}

            monkeypatch.setattr(quiz_service, "run_job", fake_run_job)
            monkeypatch.setattr(app.state.runtime, "pipeline", lambda: SimpleNamespace())
            # Async wait via client portal on event loop
            async def _run():
                await quiz_service.run_queued_job(
                    app.state.runtime,
                    sqlite_db,
                    app.state.core,
                    app.state.document,
                    CurrentUser(id=teacher_b, school_id=school_id, roles=("LECTURER",), status="ACTIVE"),
                    class_id,
                    job_target,
                    "cid-dedup",
                )

            asyncio.run(_run())
            assert len(captured_bank) == 1
            ids_seen = {did for did, _txt in captured_bank[0]}
            texts_seen = " ".join(txt for _did, txt in captured_bank[0])
            assert str(draft_accepted_shared) in ids_seen
            assert str(draft_passed) not in ids_seen
            assert "UNREVIEWED PASSED ITEM" not in texts_seen
            assert str(draft_accepted_private) not in ids_seen
            assert "SECRET TEACHER LIBRARY ITEM" not in texts_seen

            # 2) P0-7 parallel forms export validation
            base_url = f"/api/v1/classes/{class_id}/quiz/jobs/{job_multi_form}/export-paper"
            ambiguous = client.post(base_url, headers=hdr_a, json={"title": "Xuất gộp"})
            assert ambiguous.status_code == 422
            assert ambiguous.json()["error"]["code"] == "FORM_INDEX_REQUIRED"

            mixed = client.post(
                base_url,
                headers=hdr_a,
                json={"draft_ids": [str(f1_draft), str(f2_draft)]},
            )
            assert mixed.status_code == 422
            assert mixed.json()["error"]["code"] == "MIXED_PARALLEL_FORMS"

            mismatch = client.post(
                base_url,
                headers=hdr_a,
                json={"form_index": 2, "draft_ids": [str(f1_draft)]},
            )
            assert mismatch.status_code == 422
            assert mismatch.json()["error"]["code"] == "FORM_INDEX_MISMATCH"

            exp_f2 = client.post(
                base_url,
                headers=hdr_a,
                json={"form_index": 2, "title": "Đề 02"},
            )
            assert exp_f2.status_code == 200
            assert len(exported_papers[-1]["items"]) == 1
            assert exported_papers[-1]["items"][0]["item"]["stem"] == "Câu hỏi Đề 2?"
        finally:
            client.portal.call(http.aclose)
