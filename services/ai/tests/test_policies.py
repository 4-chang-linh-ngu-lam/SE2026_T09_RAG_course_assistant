import asyncio
import json
from datetime import UTC, datetime
from threading import Event
from uuid import uuid4

import httpx
import pytest

from app.common.errors import AppError
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import HttpDocumentClient, LocalDevDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.modules.analytics_export.service import TopicParticipation, summarize_topics
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus, TutorMode
from app.modules.tutor.service import (
    authorize_new_turn,
    history_sources,
    project_history_message,
    sse_message,
)
from app.runtime.executor import RagExecutor
from app.runtime.rag_runtime import CancelRegistry


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        ("clear", None),
        ("active", 403),
        ("malformed", 503),
        ("mismatch", 503),
        ("down", 503),
        ("archived", 403),
    ],
)
def test_new_tutor_turn_is_fail_closed(decision, expected, service_auth):
    user = CurrentUser(id=uuid4(), school_id=uuid4(), status="ACTIVE", roles=("STUDENT",))
    class_id, doc_id, version = uuid4(), uuid4(), uuid4()
    touched = []
    settings = service_auth.settings(
        document_mode="http",
        document_api_url="http://document.test",
        learning_mode="http",
        learning_api_url="http://learning.test",
    )

    def upstream(request):
        touched.append(request)
        assert request.headers["Authorization"].startswith("Bearer ")
        if request.url.path == "/internal/v1/authorization/check":
            assert json.loads(request.content)["action"] == "AI_QUERY"
            return httpx.Response(
                200,
                json={"allowed": decision != "archived"},
            )
        if request.url.host == "learning.test":
            assert request.url.path == "/internal/v1/assessment-policy/check"
            payload = json.loads(request.content)
            assert payload == {
                "user_id": str(user.id),
                "classroom_id": str(class_id),
                "action": "AI_TUTOR",
            }
            if decision == "down":
                raise httpx.ConnectError("host unavailable")
            if decision == "active":
                return httpx.Response(200, json={"policy": "BLOCK", "reason": "active"})
            return httpx.Response(
                200,
                json={
                    "policy": "INVALID" if decision == "malformed" else "ALLOW",
                    "reason": "" if decision == "mismatch" else "verified",
                },
            )
        assert request.url.path == f"/internal/v1/classrooms/{class_id}/rag-scope"
        return httpx.Response(
            200,
            json={
                "classroom_id": str(class_id),
                "documents": [
                    {
                        "document_id": str(doc_id),
                        "version_id": str(version),
                        "index_ref": "index-v1",
                    }
                ],
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            args = (
                CoreClient(http, settings),
                HttpDocumentClient(http, settings),
                HttpLearningClient(http, settings),
                user,
                class_id,
                str(uuid4()),
            )
            if expected is None:
                snapshot = await authorize_new_turn(*args)
                assert snapshot.source_ids == {str(version)}
                assert snapshot.grants[0].document_version_id == version
            else:
                with pytest.raises(AppError) as error:
                    await authorize_new_turn(*args)
                assert error.value.status_code == expected
                assert all(req.url.host != "document.test" for req in touched)

    asyncio.run(run())


def test_private_history_masks_revoked_sources_and_step_state(service_auth):
    owner = CurrentUser(id=uuid4(), school_id=uuid4(), status="ACTIVE", roles=("STUDENT",))
    admin = CurrentUser(id=uuid4(), school_id=owner.school_id, status="ACTIVE", roles=("ADMIN",))
    conversation = Conversation(
        id=uuid4(),
        user_id=owner.id,
        school_id=owner.school_id,
        class_id=uuid4(),
        step_session_json={"plan": "final answer"},
        title="Title",
        default_mode=TutorMode.STEP_BY_STEP,
    )
    message = Message(
        id=uuid4(),
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        mode=TutorMode.STEP_BY_STEP,
        status=MessageStatus.COMPLETED,
        created_at=datetime.now(UTC),
        content="revoked quote",
        pedagogical_hint="final answer",
        rendered_payload_json={
            "status": "answered",
            "missing_parts": ["revoked quote"],
            "claims": [
                {
                    "text": "revoked quote",
                    "basis": "source",
                    "citations": [
                        {"source_id": "old", "quote": "revoked quote", "location": {"page": 2}}
                    ],
                },
                {
                    "text": "current quote",
                    "basis": "source",
                    "citations": [
                        {"source_id": "new", "quote": "current quote", "location": {"page": 3}}
                    ],
                },
            ],
        },
    )
    settings = service_auth.settings()

    def check(request):
        assert request.url.path == "/internal/v1/authorization/check"
        assert json.loads(request.content)["action"] == "AI_QUERY"
        return httpx.Response(200, json={"allowed": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(check)) as http:
            core = CoreClient(http, settings)
            doc = LocalDevDocumentClient({}, {})
            for caller in (admin, owner.model_copy(update={"school_id": uuid4()})):
                with pytest.raises(AppError) as error:
                    await history_sources(core, doc, caller, conversation, str(uuid4()))
                assert error.value.status_code == 404
            assert not await history_sources(core, doc, owner, conversation, str(uuid4()))

    asyncio.run(run())
    wire = sse_message(project_history_message(message, frozenset({"new"}))).decode()
    assert "revoked quote" not in wire
    assert "final answer" not in wire
    assert "current quote" in wire and "source_access_revoked" in wire
    assert wire.startswith("event: message\ndata: ") and wire.endswith("\n\n")
    assert message.rendered_payload_json["claims"][0]["text"] == "revoked quote"


def test_topic_summary_deduplication_and_complementary_suppression():
    school, klass, small, overlapping, safe = (uuid4() for _ in range(5))
    students = [uuid4() for _ in range(10)]
    rows = [TopicParticipation(school, klass, student, overlapping) for student in students[:5]]
    rows.extend(TopicParticipation(school, klass, students[0], small) for _ in range(10))
    rows.extend(TopicParticipation(school, klass, student, safe) for student in students[5:])
    result = summarize_topics(rows, school_id=school, class_id=klass)
    assert [(item.topic_id, item.students) for item in result] == [(safe, 5)]
    with pytest.raises(ValueError):
        summarize_topics(rows, school_id=school, class_id=uuid4())


def test_executor_retains_capacity_until_cancelled_request_worker_finishes():
    started, release = Event(), Event()

    def blocking():
        started.set()
        if not release.wait(5):
            raise RuntimeError("test worker timed out")

    async def run():
        executor = RagExecutor(1, 0.05)
        try:
            task = asyncio.create_task(executor.run(blocking))
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(AppError) as error:
                await executor.run(lambda: None)
            assert error.value.status_code == 503
            release.set()
            assert await executor.run(lambda: 42) == 42
        finally:
            release.set()
            await executor.close()

    asyncio.run(run())


def test_runtime_cancellation_is_scoped_to_active_operations():
    registry = CancelRegistry()
    active, unrelated = uuid4(), uuid4()
    with registry.track(active) as cancelled:
        assert not registry.cancel(unrelated) and not cancelled.is_set()
        assert registry.cancel(active) and cancelled.is_set()
    assert not registry.cancel(active)
