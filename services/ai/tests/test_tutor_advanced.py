import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import jwt
from fastapi.testclient import TestClient
from rag.generation.pipeline import TaskResult
from sqlalchemy import select

from app.config import Settings
from app.integrations.core_client import ClassAction, CoreClient
from app.integrations.document_client import HttpDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.main import create_app
from app.modules.indexing import corpora
from app.modules.tutor import generation
from app.modules.tutor.models import Conversation, Message, MessageRole, TutorConfigRow

JWT_SECRET = "tutor-advanced-test-jwt-secret-0001"
CORE_KEY = "core-key"
DOC_KEY = "doc-key"
LEARN_KEY = "learn-key"


def _token(user_id, roles):
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "roles": list(roles),
            "session_version": 1,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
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


@contextmanager
def _make_harness(sqlite_db, monkeypatch, tmp_path):
    school_id = uuid4()
    class_id = uuid4()
    student_id = uuid4()
    doc_id = uuid4()
    version_id = uuid4()
    second_doc_id = uuid4()
    second_version_id = uuid4()
    state = {"active_sources": ["textbook"], "allow_general": False}
    pipeline_calls: list[tuple[str, dict]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/v1/auth/introspect":
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {
                        "id": str(student_id),
                        "school_id": str(school_id),
                        "roles": ["STUDENT"],
                        "status": "ACTIVE",
                    },
                },
            )
        if request.url.path == f"/api/v1/classes/{class_id}":
            return httpx.Response(
                200,
                json={
                    "id": str(class_id),
                    "school_id": str(school_id),
                    "status": "ACTIVE",
                    "grade_level": 8,
                    "teaching_role": None,
                },
            )
        if request.url.path == f"/internal/v1/classes/{class_id}/access":
            action = request.url.params["action"]
            allowed = action in {
                ClassAction.USE_AI_TUTOR.value,
                ClassAction.READ_OWN_HISTORY.value,
                ClassAction.READ_DOCUMENT_SOURCE.value,
            }
            return httpx.Response(
                200,
                json={
                    "allowed": allowed,
                    "class_id": str(class_id),
                    "user_id": str(student_id),
                    "action": action,
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": None,
                },
            )
        if request.url.path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            grants = []
            if "textbook" in state["active_sources"]:
                grants.append(
                    {
                        "document_id": str(doc_id),
                        "document_version_id": str(version_id),
                        "source_id": "textbook",
                    }
                )
            if "notes" in state["active_sources"]:
                grants.append(
                    {
                        "document_id": str(second_doc_id),
                        "document_version_id": str(second_version_id),
                        "source_id": "notes",
                    }
                )
            return httpx.Response(
                200,
                json={"class_id": str(class_id), "school_id": str(school_id), "grants": grants},
            )
        if request.url.path == "/internal/test/locate":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "class_id": str(class_id),
                    "school_id": str(school_id),
                    "document_version_id": body["document_version_id"],
                    "source_id": body["source_id"],
                    "location": {"document_name": "Sinh học 8", "page": 12},
                },
            )
        if request.url.path == "/internal/test/assessment":
            return httpx.Response(
                200,
                json={
                    "user_id": str(student_id),
                    "school_id": str(school_id),
                    "active_official_assessment": False,
                },
            )
        return httpx.Response(404)

    settings = Settings(
        core_service_key=CORE_KEY,
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key=DOC_KEY,
        document_locate_path="/internal/test/locate",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key=LEARN_KEY,
        learning_active_assessment_path="/internal/test/assessment",
        ai_index_root=tmp_path,
        ai_inline_quiz_execution=True,
    )
    app = create_app(settings)

    class FakeRetriever:
        def __init__(self, source_id: str, text: str):
            self.source_id = source_id
            self.text = text
            self.children = {f"{source_id}-c1": {"source_id": source_id}}

        def retrieve(self, _request, authorize=None):
            ids = authorize() if authorize else {f"{self.source_id}-c1"}
            assert ids == {f"{self.source_id}-c1"}
            return {
                "context": {
                    "items": [
                        {
                            "chunk_id": f"{self.source_id}-c1",
                            "source_id": self.source_id,
                            "section_path": ["Chương 1"],
                            "text": self.text,
                            "source_spans": [
                                {
                                    "start": 0,
                                    "end": len(self.text),
                                    "source_start": 0,
                                    "source_end": len(self.text),
                                }
                            ],
                        }
                    ]
                }
            }

    texts = {
        "textbook": "SECRET_REVOKED_QUOTE Quang hợp chuyển hóa ánh sáng thành năng lượng hóa học.",
        "notes": "Ghi chú bổ sung về hô hấp tế bào tạo năng lượng ATP.",
    }

    def fake_corpora(_db, _rt, snapshot):
        return iter(
            (grant, FakeRetriever(grant.source_id, texts[grant.source_id]))
            for grant in snapshot.grants
            if grant.source_id in texts
        )

    monkeypatch.setattr(corpora, "active_corpora", fake_corpora)
    monkeypatch.setattr(generation, "active_corpora", fake_corpora)

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, settings)
        app.state.document = HttpDocumentClient(http, settings)
        app.state.learning = HttpLearningClient(http, settings)
        yield SimpleNamespace(
            app=app,
            client=client,
            db=sqlite_db,
            school_id=school_id,
            class_id=class_id,
            student_id=student_id,
            state=state,
            pipeline_calls=pipeline_calls,
            headers={"Authorization": f"Bearer {_token(student_id, ('STUDENT',))}"},
        )
        client.portal.call(http.aclose)


def test_multiturn_condense_masks_revoked_quotes_and_persists_metadata(
    sqlite_db, monkeypatch, tmp_path
):
    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:
        intent_state = {"next": "DOC_QUESTION", "general_only": False}

        def run(spec, task, evidence, **_kwargs):
            h.pipeline_calls.append((spec.name, task))
            if spec.name == "qa.condense":
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "standalone_question": f"Câu hỏi độc lập: {task['question']}",
                        "intent": intent_state["next"],
                        "needs_retrieval": not intent_state["general_only"],
                    },
                )
            if spec.name == "qa.step_plan":
                quote = evidence[0]["text"]
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "planned",
                        "problem": task["problem"],
                        "final_answer": "Kết quả ẩn.",
                        "steps": [
                            {
                                "goal": "Xác định nguồn năng lượng",
                                "expected": "ATP",
                                "hint": "Xem vai trò ATP.",
                                "hint_more": "Ghi chú ATP.",
                                "evidence": [
                                    {
                                        "source_id": evidence[0]["record"]["source_id"],
                                        "quote": quote,
                                        "source_spans": [{"start": 0, "end": len(quote)}],
                                    }
                                ],
                            }
                        ],
                    },
                )
            assert spec.name == "qa.quick"
            if intent_state["general_only"]:
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "answered",
                        "claims": [
                            {
                                "text": "Kiến thức phổ thông cơ bản.",
                                "basis": "general",
                                "evidence": [],
                            }
                        ],
                    },
                )
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": f"Tóm tắt từ nguồn: {quote}",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": [{"start": 0, "end": len(quote)}],
                                }
                            ],
                        }
                    ],
                },
            )

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_resp = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Sinh học", "default_mode": "QUICK_QA"},
        )
        assert conv_resp.status_code == 201
        conv_id = conv_resp.json()["id"]
        conv_uuid = UUID(conv_id)
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        # Turn 1: no prior history -> condense must NOT run.
        r1 = h.client.post(
            msg_url,
            headers=h.headers,
            json={"text": "Quang hợp là quá trình sinh học gì ở thực vật?"},
        )
        assert r1.status_code == 200
        assert _sse_events(r1)[-1][1]["status"] == "COMPLETED"
        assert [name for name, _ in h.pipeline_calls] == ["qa.quick"]

        with h.db.SessionLocal() as session:
            m1 = session.scalars(
                select(Message)
                .where(Message.conversation_id == conv_uuid, Message.role == MessageRole.ASSISTANT)
                .order_by(Message.created_at)
            ).all()
            assert len(m1) == 1
            assert m1[0].knowledge_type == "CLASS_SOURCE"
            assert m1[0].step_number is None

        # Turn 2: deictic follow-up -> condense runs and sets context_hint on qa.quick.
        h.pipeline_calls.clear()
        r2 = h.client.post(msg_url, headers=h.headers, json={"text": "Còn vai trò của nó thì sao?"})
        assert r2.status_code == 200
        assert [name for name, _ in h.pipeline_calls] == ["qa.condense", "qa.quick"]
        assert "context_hint" in h.pipeline_calls[1][1]
        assert h.pipeline_calls[1][1]["context_hint"].startswith("Câu hỏi độc lập:")

        # Revoke textbook, grant notes -> Turn 3 must NOT leak textbook quote into condense history.
        h.state["active_sources"] = ["notes"]
        h.pipeline_calls.clear()
        r3 = h.client.post(
            msg_url, headers=h.headers, json={"text": "Điều đó liên quan hô hấp thế nào?"}
        )
        assert r3.status_code == 200
        condense_task = h.pipeline_calls[0][1]
        assert h.pipeline_calls[0][0] == "qa.condense"
        condense_history_text = json.dumps(condense_task["history"], ensure_ascii=False)
        assert "SECRET_REVOKED_QUOTE" not in condense_history_text

        # Intent routing: OUT_OF_SCOPE -> DECLINE; META -> fixed reply; EXERCISE_HELP -> STEP_BY_STEP
        intent_state["next"] = "OUT_OF_SCOPE"
        out_events = _sse_events(
            h.client.post(msg_url, headers=h.headers, json={"text": "Nó giá bao nhiêu?"})
        )
        assert out_events[-1][1]["rendered"]["status"] == "insufficient_evidence"
        assert "ngoài phạm vi" in (out_events[-1][1]["rendered"]["notice"] or "")

        intent_state["next"] = "META"
        meta_events = _sse_events(
            h.client.post(msg_url, headers=h.headers, json={"text": "Cậu là ai vậy?"})
        )
        assert "Lumi" in meta_events[-1][1]["rendered"]["claims"][0]["text"]

        # C4: EXERCISE_HELP in QUICK_QA stays QUICK_QA with guidance_only=True (no forced step_session)
        intent_state["next"] = "EXERCISE_HELP"
        h.pipeline_calls.clear()
        quick_ex_events = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Giúp mình làm bài đó với", "mode": "QUICK_QA"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.condense", "qa.quick"]
        assert h.pipeline_calls[1][1]["guidance_only"] is True
        assert "step" not in quick_ex_events[-1][1]["rendered"]
        with h.db.SessionLocal() as session:
            conv = session.get(Conversation, conv_uuid)
            assert conv.step_session_json is None

        # EXERCISE_HELP in STEP_BY_STEP starts step_plan and saves step_session + metadata
        h.pipeline_calls.clear()
        step_events = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Giúp mình làm bài đó với", "mode": "STEP_BY_STEP"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.condense", "qa.step_plan"]
        assert step_events[-1][1]["rendered"]["step"] == {
            "state": "HINT",
            "step": 1,
            "total_steps": 1,
            "allow_solution_reveal": True,
            "valid_attempts": 0,
            "hint_reveal_after": 3,
            "attempts_until_reveal": 3,
            "can_reveal_solution": False,
        }

        with h.db.SessionLocal() as session:
            conv = session.get(Conversation, conv_uuid)
            assert conv.step_session_json is not None
            latest = session.scalars(
                select(Message)
                .where(Message.conversation_id == conv_uuid, Message.role == MessageRole.ASSISTANT)
                .order_by(Message.created_at.desc())
            ).first()
            assert latest.step_number == 1 and latest.total_steps == 1
            assert latest.knowledge_type == "CLASS_SOURCE"

        # Enable allow_general_knowledge and check GENERAL_KNOWLEDGE metadata persistence
        with h.db.SessionLocal.begin() as session:
            session.add(
                TutorConfigRow(
                    class_id=h.class_id,
                    school_id=h.school_id,
                    allow_general_knowledge=True,
                    hint_reveal_after=3,
                    allow_solution_reveal=True,
                    guidance_level="balanced",
                    max_answer_words=150,
                    updated_by=uuid4(),
                )
            )
        intent_state["next"] = "GENERAL"
        intent_state["general_only"] = True
        assert (
            h.client.post(
                msg_url, headers=h.headers, json={"text": "Giải thích thêm điều đó"}
            ).status_code
            == 200
        )
        with h.db.SessionLocal() as session:
            latest = session.scalars(
                select(Message)
                .where(Message.conversation_id == conv_uuid, Message.role == MessageRole.ASSISTANT)
                .order_by(Message.created_at.desc())
            ).first()
            assert latest.knowledge_type == "GENERAL_KNOWLEDGE"


def test_retry_of_message_id_reuses_user_message_and_validates_target(
    sqlite_db, monkeypatch, tmp_path
):
    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:
        seen_calls = []

        def run(spec, task, evidence, **_kwargs):
            seen_calls.append(spec.name)
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Quang hợp diễn ra ở lục lạp.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": [{"start": 0, "end": len(quote)}],
                                }
                            ],
                        }
                    ],
                },
            )

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_id = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Retry"},
        ).json()["id"]
        conv_uuid = UUID(conv_id)
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        first = h.client.post(msg_url, headers=h.headers, json={"text": "Quang hợp diễn ra ở đâu?"})
        assert first.status_code == 200
        first_assistant_id = _sse_events(first)[-1][1]["id"]

        with h.db.SessionLocal() as session:
            user_msgs = session.scalars(
                select(Message).where(
                    Message.conversation_id == conv_uuid, Message.role == MessageRole.USER
                )
            ).all()
            assert len(user_msgs) == 1
            u1_id = user_msgs[0].id

        # Non-ASK retry must fail validation (422)
        assert (
            h.client.post(
                msg_url,
                headers=h.headers,
                json={
                    "operation": "HINT",
                    "mode": "STEP_BY_STEP",
                    "retry_of_message_id": str(u1_id),
                },
            ).status_code
            == 422
        )
        # Missing / ASSISTANT target must return 404
        assert (
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"retry_of_message_id": str(uuid4())},
            ).status_code
            == 404
        )
        assert (
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"retry_of_message_id": first_assistant_id},
            ).status_code
            == 404
        )

        # Valid retry must not create duplicate USER message, links retry_of_message_id, skips condense
        seen_calls.clear()
        retried = h.client.post(
            msg_url, headers=h.headers, json={"retry_of_message_id": str(u1_id)}
        )
        assert retried.status_code == 200
        retry_assistant_id = _sse_events(retried)[-1][1]["id"]
        assert seen_calls == ["qa.quick"]

        with h.db.SessionLocal() as session:
            user_msgs = session.scalars(
                select(Message).where(
                    Message.conversation_id == conv_uuid, Message.role == MessageRole.USER
                )
            ).all()
            assert len(user_msgs) == 1
            retry_assistant = session.get(Message, UUID(retry_assistant_id))
            assert retry_assistant.retry_of_message_id == u1_id


def test_step_side_questions_hints_config_and_terminal_summaries(sqlite_db, monkeypatch, tmp_path):
    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:

        def run(spec, task, evidence, **_kwargs):
            h.pipeline_calls.append((spec.name, task))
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
            if spec.name == "qa.step_plan":
                quote = evidence[0]["text"]
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "planned",
                        "problem": task["problem"],
                        "final_answer": "42",
                        "steps": [
                            {
                                "goal": "Tính hệ số",
                                "expected": "42",
                                "hint": "Gợi ý bước 1.",
                                "hint_more": "Gợi ý mạnh hơn cho bước 1.",
                                "evidence": [
                                    {
                                        "source_id": evidence[0]["record"]["source_id"],
                                        "quote": quote,
                                        "source_spans": [{"start": 0, "end": len(quote)}],
                                    }
                                ],
                            }
                        ],
                    },
                )
            raise AssertionError(f"Unexpected task call: {spec.name}")

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_id = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Step Flow", "default_mode": "STEP_BY_STEP"},
        ).json()["id"]
        conv_uuid = UUID(conv_id)
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        # 1) Turn-1 OUT_OF_SCOPE and META route directly without qa.condense
        h.pipeline_calls.clear()
        meta = _sse_events(
            h.client.post(msg_url, headers=h.headers, json={"text": "Chào Lumi, bạn là ai?"})
        )
        assert "Lumi" in meta[-1][1]["rendered"]["claims"][0]["text"]
        assert h.pipeline_calls == []

        oos = _sse_events(
            h.client.post(msg_url, headers=h.headers, json={"text": "Hôm nay thời tiết thế nào?"})
        )
        assert "ngoài phạm vi" in (oos[-1][1]["rendered"]["notice"] or "")
        assert h.pipeline_calls == []

        # 2) Start a STEP_BY_STEP session
        start = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Quang hợp tạo chất gì?", "mode": "STEP_BY_STEP"},
            )
        )
        assert start[-1][1]["rendered"]["step"]["state"] == "HINT"

        # Changing max_answer_words in TutorConfig must NOT break active step session with 409
        with h.db.SessionLocal.begin() as session:
            session.add(
                TutorConfigRow(
                    class_id=h.class_id,
                    school_id=h.school_id,
                    allow_general_knowledge=False,
                    hint_reveal_after=3,
                    allow_solution_reveal=True,
                    guidance_level="balanced",
                    max_answer_words=180,
                    updated_by=uuid4(),
                )
            )

        # 3) Sending "tiếp theo như nào" with operation="CHECK" gives hint_more instead of grading!
        h.pipeline_calls.clear()
        hint_evt = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"operation": "CHECK", "mode": "STEP_BY_STEP", "text": "tiếp theo như nào"},
            )
        )
        assert "Gợi ý mạnh hơn" in hint_evt[-1][1]["rendered"]["claims"][0]["text"]
        assert h.pipeline_calls == []

        # 4) Side-question with empty retrieval preserves active step_session in DB & response!
        monkeypatch.setattr(generation, "_retrieve", lambda *_a, **_kw: [])
        monkeypatch.setattr(generation, "_retrieve_multi", lambda *_a, **_kw: [])
        monkeypatch.setattr(
            generation,
            "expand_query",
            lambda *_a, **_kw: {"queries": [], "provenance": []},
        )
        side_evt = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={
                    "operation": "ASK",
                    "mode": "STEP_BY_STEP",
                    "text": "Tại sao lại dùng đạo hàm ở đây?",
                },
            )
        )
        assert side_evt[-1][1]["rendered"]["status"] == "insufficient_evidence"
        assert side_evt[-1][1]["rendered"]["step"] == {
            "state": "HINT",
            "step": 1,
            "total_steps": 1,
            "allow_solution_reveal": True,
            "valid_attempts": 0,
            "hint_reveal_after": 3,
            "attempts_until_reveal": 3,
            "can_reveal_solution": False,
        }
        with h.db.SessionLocal() as session:
            conv = session.get(Conversation, conv_uuid)
            assert conv is not None and conv.step_session_json is not None

        # Side-question sent via operation="CHECK" also routes to QUICK_QA and keeps step_session
        side_check = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={
                    "operation": "CHECK",
                    "mode": "STEP_BY_STEP",
                    "text": "Tại sao lại dùng đạo hàm ở đây?",
                },
            )
        )
        assert side_check[-1][1]["rendered"]["step"] == {
            "state": "HINT",
            "step": 1,
            "total_steps": 1,
            "allow_solution_reveal": True,
            "valid_attempts": 0,
            "hint_reveal_after": 3,
            "attempts_until_reveal": 3,
            "can_reveal_solution": False,
        }
        with h.db.SessionLocal() as session:
            conv = session.get(Conversation, conv_uuid)
            assert conv is not None and conv.step_session_json is not None

        # 5) Correct final check renders final_answer from summary
        solved = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"operation": "CHECK", "mode": "STEP_BY_STEP", "text": "42"},
            )
        )
        assert solved[-1][1]["rendered"]["step"]["state"] == "SOLVED"
        assert "42" in solved[-1][1]["rendered"]["claims"][0]["text"]

        # 6) New session + REVEAL renders step breakdown and final answer
        monkeypatch.undo()
        with _make_harness(sqlite_db, monkeypatch, tmp_path) as h2:
            monkeypatch.setattr(h2.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
            c2 = h2.client.post(
                f"/api/v1/classes/{h2.class_id}/tutor/conversations",
                headers=h2.headers,
                json={"title": "Reveal Flow", "default_mode": "STEP_BY_STEP"},
            ).json()["id"]
            u2 = f"/api/v1/tutor/conversations/{c2}/messages"
            _sse_events(
                h2.client.post(
                    u2, headers=h2.headers, json={"text": "Tính A", "mode": "STEP_BY_STEP"}
                )
            )
            blocked_rev = _sse_events(
                h2.client.post(
                    u2, headers=h2.headers, json={"operation": "REVEAL", "mode": "STEP_BY_STEP"}
                )
            )
            assert blocked_rev[-1][1]["status"] == "FAILED"
            with h2.db.SessionLocal.begin() as session:
                conv2 = session.get(Conversation, UUID(c2))
                conv2.step_session_json = {**conv2.step_session_json, "valid_attempts": 3}
            rev = _sse_events(
                h2.client.post(
                    u2, headers=h2.headers, json={"operation": "REVEAL", "mode": "STEP_BY_STEP"}
                )
            )
            rev_text = rev[-1][1]["rendered"]["claims"][0]["text"]
            assert "Bước 1 (Tính hệ số): 42" in rev_text
            assert "Kết quả cuối cùng: 42" in rev_text


def test_revoked_step_session_never_leaks_to_ask_clarify_or_step_operations(
    sqlite_db, monkeypatch, tmp_path
):
    from threading import Event

    from rag.generation.policy.config import TutorConfig
    from rag.generation.tasks.qa.step import StepSession

    from app.integrations.document_client import ActiveGrant, GrantSnapshot
    from app.modules.tutor.models import TutorMode

    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:
        secret_problem = "SECRET_REVOKED_PROBLEM_991 Giải phương trình f(x) = 0"
        secret_goal = "SECRET_REVOKED_GOAL_992 Tách nhân tử"

        def run(spec, task, evidence, **_kwargs):
            h.pipeline_calls.append((spec.name, task))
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
            if spec.name == "qa.step_plan":
                quote = evidence[0]["text"]
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "planned",
                        "problem": secret_problem,
                        "final_answer": "x = 2",
                        "steps": [
                            {
                                "goal": secret_goal,
                                "expected": "x = 2",
                                "hint": "Thử đặt nhân tử chung.",
                                "hint_more": "Đặt x - 2 làm nhân tử.",
                                "evidence": [
                                    {
                                        "source_id": evidence[0]["record"]["source_id"],
                                        "quote": quote,
                                        "source_spans": [{"start": 0, "end": len(quote)}],
                                    }
                                ],
                            }
                        ],
                    },
                )
            assert spec.name == "qa.quick"
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Hô hấp tế bào tạo năng lượng ATP.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": [{"start": 0, "end": len(quote)}],
                                }
                            ],
                        }
                    ],
                },
            )

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_id = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Step Revoke", "default_mode": "STEP_BY_STEP"},
        ).json()["id"]
        conv_uuid = UUID(conv_id)
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        started = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Hướng dẫn em bài tập trong tài liệu", "mode": "STEP_BY_STEP"},
            )
        )
        assert started[-1][1]["rendered"]["step"]["state"] == "HINT"

        # Revoke textbook and switch active grant to notes.
        h.state["active_sources"] = ["notes"]
        h.pipeline_calls.clear()

        # Non-ASK operations on a revoked step session must fail closed with 403 before model calls.
        for op, text in (("HINT", ""), ("CHECK", "x = 2"), ("REVEAL", "")):
            resp = h.client.post(
                msg_url,
                headers=h.headers,
                json={"operation": op, "mode": "STEP_BY_STEP", "text": text},
            )
            assert resp.status_code == 403
            assert h.pipeline_calls == []

        # ASK clarify question in STEP_BY_STEP must NOT inject revoked plan problem/goal into prompt or retrieval!
        ask_resp = h.client.post(
            msg_url,
            headers=h.headers,
            json={
                "operation": "ASK",
                "mode": "STEP_BY_STEP",
                "text": "Giải thích khái niệm hô hấp tế bào là gì?",
            },
        )
        assert ask_resp.status_code == 200
        ask_events = _sse_events(ask_resp)
        assert ask_events[-1][1]["status"] == "COMPLETED"
        serialized_calls = json.dumps(h.pipeline_calls, ensure_ascii=False)
        assert secret_problem not in serialized_calls
        assert secret_goal not in serialized_calls
        with h.db.SessionLocal() as session:
            conv = session.get(Conversation, conv_uuid)
            assert conv is not None and conv.step_session_json is None

        # Direct generate_turn defense-in-depth with an in-memory revoked StepSession:
        revoked_session = StepSession(
            plan={
                "problem": secret_problem,
                "final_answer": "x = 2",
                "_ai_sources": ["textbook"],
                "steps": [{"goal": secret_goal, "expected": "x = 2", "evidence": []}],
            },
            config=TutorConfig().to_dict(),
        )
        h.pipeline_calls.clear()
        notes_scope = GrantSnapshot(
            class_id=h.class_id,
            school_id=h.school_id,
            grants=(
                ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="notes"),
            ),
        )
        generation.generate_turn(
            "Tại sao lại như vậy?",
            TutorMode.STEP_BY_STEP,
            revoked_session,
            notes_scope,
            Event(),
            runtime=h.app.state.runtime,
            database=h.db,
            config=TutorConfig(),
            grade=8,
            operation="ASK",
        )
        assert secret_problem not in json.dumps(h.pipeline_calls, ensure_ascii=False)
        assert secret_goal not in json.dumps(h.pipeline_calls, ensure_ascii=False)


def test_exercise_and_conceptual_routing_and_recent_history_context(
    sqlite_db, monkeypatch, tmp_path
):
    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:

        def run(spec, task, evidence, **_kwargs):
            h.pipeline_calls.append((spec.name, task))
            if spec.name == "qa.condense":
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "standalone_question": task["question"],
                        "intent": "EXERCISE_HELP",
                        "needs_retrieval": True,
                    },
                )
            if spec.name == "qa.step_plan":
                quote = evidence[0]["text"]
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "planned",
                        "problem": task["problem"],
                        "final_answer": "y = C1 e^{2x} + C2 e^{3x}",
                        "steps": [
                            {
                                "goal": "Lập phương trình đặc trưng",
                                "expected": "r^2 - 5r + 6 = 0",
                                "hint": "Thử nghiệm y = e^{rx}.",
                                "hint_more": "Thay vào phương trình rồi rút gọn theo e^{rx}.",
                                "evidence": [
                                    {
                                        "source_id": evidence[0]["record"]["source_id"],
                                        "quote": quote,
                                        "source_spans": [{"start": 0, "end": len(quote)}],
                                    }
                                ],
                            }
                        ],
                    },
                )
            assert spec.name == "qa.quick"
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "C1 và C2 được xác định từ hai điều kiện ban đầu.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": [{"start": 0, "end": len(quote)}],
                                }
                            ],
                        }
                    ],
                },
            )

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_id = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Vi phân", "default_mode": "QUICK_QA"},
        ).json()["id"]
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        # 1a) C4: "Giải giúp mình phương trình ..." in QUICK_QA stays QUICK_QA + guidance_only=True
        h.pipeline_calls.clear()
        r1_quick = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={
                    "text": "Giải giúp mình phương trình y'' - 5y' + 6y = 0.",
                    "mode": "QUICK_QA",
                },
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.quick"]
        assert h.pipeline_calls[0][1]["guidance_only"] is True
        assert "step" not in r1_quick[-1][1]["rendered"]

        # 1b) Same exercise in STEP_BY_STEP starts qa.step_plan
        h.pipeline_calls.clear()
        r1 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={
                    "text": "Giải giúp mình phương trình y'' - 5y' + 6y = 0.",
                    "mode": "STEP_BY_STEP",
                },
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.step_plan"]
        assert r1[-1][1]["rendered"]["step"]["state"] == "HINT"

        # Mark the step session finished so the follow-up tests QUICK_QA routing with history.
        with h.db.SessionLocal.begin() as session:
            conv = session.get(Conversation, UUID(conv_id))
            conv.step_session_json = {**conv.step_session_json, "state": "REVEALED"}

        # 2) Follow-up "C_1 C_2 tính như nào" -> routes to QUICK_QA even if condense returns EXERCISE_HELP,
        #    and passes recent conversation context into qa.quick context_hint.
        h.pipeline_calls.clear()
        r2 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "C_1 C_2 tính như nào", "mode": "STEP_BY_STEP"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.condense", "qa.quick"]
        assert r2[-1][1]["status"] == "COMPLETED"
        quick_hint = h.pipeline_calls[1][1]["context_hint"]
        assert "Hội thoại gần đây:" in quick_hint
        assert "y'' - 5y' + 6y = 0" in quick_hint

        # 3) General method question "cách giải phương trình đẳng cấp" (no concrete equation "=")
        #    must route to QUICK_QA rather than starting a STEP_BY_STEP quiz.
        h.pipeline_calls.clear()
        r3 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "cách giải phương trình đẳng cấp", "mode": "STEP_BY_STEP"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.quick"]
        assert r3[-1][1]["status"] == "COMPLETED"


def test_p2_exercise_without_keyword_fallbacks_and_five_gate_soft_landing(
    sqlite_db, monkeypatch, tmp_path
):
    from threading import Event

    from rag.generation.policy.config import TutorConfig

    from app.integrations.document_client import ActiveGrant, GrantSnapshot
    from app.modules.tutor.models import TutorMode
    from app.modules.tutor.streaming import TurnResult

    with _make_harness(sqlite_db, monkeypatch, tmp_path) as h:
        scenarios = {
            "step_plan_fail": False,
            "quick_mode": "ok",  # "ok" | "incomplete" | "schema_fail" | "insufficient"
            "use_guidance_check": False,
        }

        def run(spec, task, evidence, **_kwargs):
            h.pipeline_calls.append((spec.name, task))
            if spec.name == "qa.condense":
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "standalone_question": task["question"],
                        "intent": "EXERCISE_HELP" if "y''" in task["question"] else "DOC_QUESTION",
                        "needs_retrieval": True,
                    },
                )
            if spec.name == "qa.expand_query":
                return TaskResult(spec.name, spec.version, ok=True, value={"queries": []})
            if spec.name == "qa.step_plan":
                if scenarios["step_plan_fail"]:
                    return TaskResult(
                        spec.name,
                        spec.version,
                        ok=False,
                        error_code="generation_not_complete",
                    )
                quote = evidence[0]["text"]
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={
                        "status": "planned",
                        "problem": task["problem"],
                        "final_answer": "y = C1 e^{2x} + C2 e^{3x}",
                        "steps": [
                            {
                                "goal": "Lập phương trình đặc trưng",
                                "expected": "r^2 - 5r + 6 = 0",
                                "hint": "Thử y = e^{rx}.",
                                "hint_more": "Thay vào rồi rút gọn.",
                                "evidence": [
                                    {
                                        "source_id": evidence[0]["record"]["source_id"],
                                        "quote": quote,
                                        "source_spans": [{"start": 0, "end": len(quote)}],
                                    }
                                ],
                            }
                        ],
                    },
                )
            assert spec.name == "qa.quick"
            if scenarios["quick_mode"] == "incomplete" and task.get("max_claims") is None:
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=False,
                    error_code="generation_not_complete",
                )
            if scenarios["quick_mode"] == "schema_fail" and len(evidence) > 5:
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=False,
                    error_code="schema_violation",
                )
            if scenarios["quick_mode"] == "insufficient":
                return TaskResult(
                    spec.name,
                    spec.version,
                    ok=True,
                    value={"status": "insufficient_evidence", "claims": [], "missing_parts": []},
                )
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Đặt y = e^{rx} rồi rút ra phương trình đặc trưng.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": [{"start": 0, "end": len(quote)}],
                                }
                            ],
                        }
                    ],
                },
            )

        monkeypatch.setattr(h.app.state.runtime, "pipeline", lambda: SimpleNamespace(run=run))
        conv_id = h.client.post(
            f"/api/v1/classes/{h.class_id}/tutor/conversations",
            headers=h.headers,
            json={"title": "Vi phân P2", "default_mode": "QUICK_QA"},
        ).json()["id"]
        msg_url = f"/api/v1/tutor/conversations/{conv_id}/messages"

        # 1a) C4: "Giải giúp mình y'' - 5y' + 6y = 0" in QUICK_QA -> qa.quick with guidance_only=True
        h.pipeline_calls.clear()
        r1_quick = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Giải giúp mình y'' - 5y' + 6y = 0.", "mode": "QUICK_QA"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.quick"]
        assert h.pipeline_calls[0][1]["guidance_only"] is True
        assert "step" not in r1_quick[-1][1]["rendered"]

        # 1b) Same exercise in STEP_BY_STEP -> qa.step_plan
        h.pipeline_calls.clear()
        r1 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Giải giúp mình y'' - 5y' + 6y = 0.", "mode": "STEP_BY_STEP"},
            )
        )
        assert [name for name, _ in h.pipeline_calls] == ["qa.step_plan"]
        assert r1[-1][1]["rendered"]["step"]["state"] == "HINT"

        # Finish step session so next test starts cleanly
        with h.db.SessionLocal.begin() as session:
            conv = session.get(Conversation, UUID(conv_id))
            conv.step_session_json = {**conv.step_session_json, "state": "REVEALED"}

        # 2) When step_plan fails with generation_not_complete, fall back to qa.quick(guidance_only=True)
        scenarios["step_plan_fail"] = True
        h.pipeline_calls.clear()
        r2 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Giải giúp mình y'' - 4y = 0", "mode": "STEP_BY_STEP"},
            )
        )
        assert r2[-1][1]["status"] == "COMPLETED"
        quick_calls = [task for name, task in h.pipeline_calls if name == "qa.quick"]
        assert len(quick_calls) == 1
        assert quick_calls[0]["guidance_only"] is True
        scenarios["step_plan_fail"] = False

        # 3) generation_not_complete triggers retry with max_claims=2
        scenarios["quick_mode"] = "incomplete"
        h.pipeline_calls.clear()
        r3 = _sse_events(
            h.client.post(
                msg_url,
                headers=h.headers,
                json={"text": "Quang hợp chuyển hóa gì?", "mode": "QUICK_QA"},
            )
        )
        quick_calls = [task for name, task in h.pipeline_calls if name == "qa.quick"]
        assert len(quick_calls) == 2 and quick_calls[1]["max_claims"] == 2
        assert r3[-1][1]["rendered"]["status"] == "answered"
        scenarios["quick_mode"] = "ok"

        # 4) 5-gate soft landing pointer: G1 consensus + G2 content terms + G3 non-TOC + G4 valid page
        def make_ev(text, arms, *, page=56, source_id="notes"):
            return [
                {
                    "id": "S1",
                    "title": "Chương 3 > Phương trình đẳng cấp",
                    "text": text,
                    "record": {
                        "source_id": source_id,
                        "section_path": ["Chương 3", "Phương trình đẳng cấp"],
                        "text": text,
                        "page": page,
                        "_retrieval_arms": arms,
                        "source_spans": [
                            {
                                "start": 0,
                                "end": len(text),
                                "source_start": 0,
                                "source_end": len(text),
                                "page": page,
                            }
                        ],
                    },
                }
            ]

        good_ev = make_ev(
            "Phương trình đẳng cấp bậc p có dạng thuần nhất và giải bằng phép đặt ẩn phụ u = y/x.",
            ["dense", "lexical"],
        )
        ptr_ok = generation._build_soft_landing_pointer(
            "cách giải phương trình đẳng cấp", good_ev, intent="DOC_QUESTION"
        )
        assert ptr_ok is not None
        assert ptr_ok["status"] == "insufficient_evidence"
        assert "Tài liệu lớp chưa đủ căn cứ" in ptr_ok["claims"][0]["text"]

        # G1 failure: only lexical arm -> blocked
        assert (
            generation._build_soft_landing_pointer(
                "cách giải phương trình đẳng cấp",
                make_ev(good_ev[0]["text"], ["lexical"]),
                intent="DOC_QUESTION",
            )
            is None
        )
        # G3 failure: TOC dotted line -> blocked
        assert (
            generation._build_soft_landing_pointer(
                "cách giải phương trình đẳng cấp",
                make_ev("Mục lục ........ phương trình đẳng cấp ........ 56", ["dense", "lexical"]),
                intent="DOC_QUESTION",
            )
            is None
        )
        # G4 failure inside locate_citations: if locate returns None, soft landing reverts to plain refusal
        snap = GrantSnapshot(
            class_id=h.class_id,
            school_id=h.school_id,
            grants=(ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="notes"),),
        )
        soft_turn = TurnResult(generation._render(ptr_ok), [], None)
        soft_turn.rendered["_soft_landing"] = True

        async def _locate_none(*_a, **_kw):
            return None

        async def _locate_page(*_a, **_kw):
            return SimpleNamespace(
                model_dump=lambda exclude_none=True: {"document_name": "Giáo trình Vi phân", "page": 56}
            )

        bad_services = SimpleNamespace(
            document=SimpleNamespace(locate=_locate_none),
            runtime=h.app.state.runtime,
            correlation_id="cid-1",
        )
        import asyncio

        asyncio.run(generation.locate_citations(bad_services, soft_turn, snap))
        assert soft_turn.rendered["claims"] == []
        assert "_soft_landing" not in soft_turn.rendered

        soft_turn_ok = TurnResult(generation._render(ptr_ok), [], None)
        soft_turn_ok.rendered["_soft_landing"] = True
        ok_services = SimpleNamespace(
            document=SimpleNamespace(locate=_locate_page),
            runtime=h.app.state.runtime,
            correlation_id="cid-2",
        )
        asyncio.run(generation.locate_citations(ok_services, soft_turn_ok, snap))
        assert len(soft_turn_ok.rendered["claims"]) == 1
        assert soft_turn_ok.rendered["claims"][0]["citations"][0]["location"]["page"] == 56

        # 5) C4/C6 safety guard: even if qa.condense misclassifies an exercise as DOC_QUESTION in QUICK_QA
        #    with allow_solution_reveal=False, generation forces guidance_only=True.
        h.pipeline_calls.clear()
        monkeypatch.setattr(generation, "_retrieve", lambda *_a, **_kw: good_ev)
        generation.generate_turn(
            "Giải giúp phần y' + 2y = 0 ở trên?",
            TutorMode.QUICK_QA,
            None,
            snap,
            Event(),
            history=[{"role": "user", "content": "Cho phương trình ví dụ"}],
            runtime=h.app.state.runtime,
            database=h.db,
            config=TutorConfig(allow_solution_reveal=False),
            grade=11,
            operation="ASK",
        )
        last_quick = [t for n, t in h.pipeline_calls if n == "qa.quick"][-1]
        assert last_quick["guidance_only"] is True
