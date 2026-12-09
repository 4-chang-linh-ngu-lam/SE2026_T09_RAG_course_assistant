import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from rag.citations.span_mapping import quote_spans
from rag.generation.pipeline import TaskResult
from rag.generation.policy.config import TutorConfig
from rag.indexing.rag_corpus import TextDocument, build_corpus
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.common.db import Database
from app.common.errors import AppError
from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import GrantSnapshot, LocalDevDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.main import create_app
from app.model_registry import load_metadata
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.indexing.service import (
    claim_rebuild,
    finish_unbuildable,
    publish_generation,
    record_failed_build,
    record_rebuild_needed,
)
from app.modules.learning_jobs.models import LearningAIJob, LearningAIJobStatus
from app.modules.quiz.models import DraftStatus, QuizItemDraft, QuizJob
from app.modules.quiz.service import export_draft
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus, TutorMode
from app.modules.tutor.service import set_message_terminal_status, stop_turn, store_tutor_config
from app.modules.tutor.streaming import TurnResult, stream_turn
from app.runtime.models import GenerationProvenance
from app.runtime.openrouter_budget import PostgresOpenRouterBudget
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime

AI_HOME = Path(__file__).resolve().parents[1]


def test_offline_migration_only_mentions_ai_schema(monkeypatch):
    monkeypatch.setenv("AI_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/test")
    output = StringIO()
    config = Config(AI_HOME / "alembic.ini", output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert sql.index("CREATE SCHEMA IF NOT EXISTS ai") < sql.index(
        "CREATE TABLE ai.alembic_version"
    )
    assert "ALTER TABLE ai.quiz_item_drafts ADD COLUMN slot_meta_json" in sql
    for table in load_metadata().tables:
        assert f"CREATE TABLE {table} (" in sql
    assert "core." not in sql and "public." not in sql
    assert all(
        fk.column.table.schema == "ai"
        for table in load_metadata().tables.values()
        for fk in table.foreign_keys
    )


@pytest.fixture(scope="module")
def postgres():
    url = os.getenv("AI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AI_TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    config = Config(AI_HOME / "alembic.ini")
    other_schema = f"ai_test_neighbor_{uuid4().hex}"
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("AI_DATABASE_URL", url)
        database = Database(Settings())
        with database.engine.begin() as connection:
            if inspect(connection).has_schema("ai"):
                pytest.fail("AI_TEST_DATABASE_URL must point to a fresh database")
            connection.execute(text(f'CREATE SCHEMA "{other_schema}"'))
            connection.execute(text(f'CREATE TABLE "{other_schema}".sentinel (id integer)'))
        try:
            command.upgrade(config, "head")
            yield database, config, other_schema
        finally:
            command.downgrade(config, "base")
            with database.engine.begin() as connection:
                assert inspect(connection).has_table("sentinel", schema=other_schema)
                connection.execute(text(f'DROP TABLE "{other_schema}".sentinel'))
                connection.execute(text(f'DROP SCHEMA "{other_schema}"'))
                connection.execute(text("DROP TABLE IF EXISTS ai.alembic_version"))
                connection.execute(text("DROP SCHEMA IF EXISTS ai"))
            database.close()


def test_online_migration_and_readiness(postgres):
    database, config, neighbor = postgres
    command.check(config)
    with database.engine.connect() as connection:
        assert inspect(connection).get_table_names(schema=neighbor) == ["sentinel"]
        assert sorted(inspect(connection).get_table_names(schema="ai")) == sorted(
            [
                "alembic_version",
                "conversations",
                "generation_provenance",
                "ingestion_jobs",
                "indexed_document_versions",
                "index_recovery_jobs",
                "learning_ai_jobs",
                "messages",
                "quiz_item_drafts",
                "quiz_jobs",
                "tutor_configs",
                "external_ai_budget_state",
                "external_ai_budget_reservations",
            ]
        )
    with TestClient(create_app(Settings())) as client:
        result = client.get("/health/ready")
        assert result.status_code == 200
        assert result.json()["db"] == "connected"
        command.downgrade(config, "0002_ai_quiz_slot_meta")
        try:
            assert client.get("/health/ready").status_code == 503
        finally:
            command.upgrade(config, "head")
        assert client.get("/health/ready").status_code == 200


def test_postgres_budget_ledger_is_shared_and_serializes_reservations(postgres):
    database, _, _ = postgres
    arguments = {
        "budget_usd": Decimal("0.01"),
        "prompt_price_per_million": Decimal("2.50"),
        "completion_price_per_million": Decimal("15.00"),
        "max_concurrent_requests": 8,
        "max_requests_per_minute": 10,
        "provider_quota_verified": True,
        "provider_rpm_limit": 10,
        "provider_tpm_limit": 10_000,
        "billing_safety_confirmed": True,
    }
    budget = PostgresOpenRouterBudget(database.engine, **arguments)

    def reserve(_):
        try:
            return budget.reserve(
                max_prompt_tokens=100,
                max_completion_tokens=100,
                model="test-model",
                provider="test-provider",
            )
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        reservations = list(pool.map(reserve, range(24)))
    accepted = [reservation for reservation in reservations if reservation]
    assert len(accepted) == 5

    restarted = PostgresOpenRouterBudget(database.engine, **arguments)
    snapshot = restarted.snapshot()
    assert snapshot["reserved_usd"] == "0.008750000000"
    assert snapshot["reservation_counts"] == {"RESERVED": 5}

    restarted.mark_unknown(accepted[0], reason="provider_timeout")
    after_restart = PostgresOpenRouterBudget(database.engine, **arguments).snapshot()
    assert after_restart["halted"] is True
    assert after_restart["reservation_counts"]["UNKNOWN"] == 1


def test_optimistic_tutor_config_and_terminal_status(postgres):
    database, _, _ = postgres
    school_id, class_id, user_id = uuid4(), uuid4(), uuid4()
    values = {
        "class_id": class_id,
        "school_id": school_id,
        "editor_id": user_id,
        "config": TutorConfig(),
    }
    with database.SessionLocal.begin() as session:
        assert store_tutor_config(session, expected_version=None, **values) == 1
    with database.SessionLocal.begin() as session:
        assert store_tutor_config(session, expected_version=1, **values) == 2
    with database.SessionLocal.begin() as session, pytest.raises(AppError) as conflict:
        store_tutor_config(session, expected_version=1, **values)
    assert conflict.value.status_code == 409

    def conversation():
        return Conversation(
            user_id=user_id,
            class_id=class_id,
            school_id=school_id,
            title="Private",
            default_mode=TutorMode.QUICK_QA,
        )

    with database.SessionLocal.begin() as session:
        first, second = conversation(), conversation()
        session.add_all([first, second])
        session.flush()
        message = Message(
            conversation_id=first.id,
            mode=TutorMode.QUICK_QA,
            role=MessageRole.ASSISTANT,
            status=MessageStatus.STREAMING,
        )
        session.add(message)
        session.flush()

    with database.SessionLocal.begin() as session:
        assert not set_message_terminal_status(
            session, second.id, message.id, MessageStatus.STOPPED
        )
        assert set_message_terminal_status(session, first.id, message.id, MessageStatus.STOPPED)
        assert not set_message_terminal_status(
            session, first.id, message.id, MessageStatus.COMPLETED, content="late answer"
        )

    with pytest.raises(IntegrityError), database.SessionLocal.begin() as session:
        session.add(
            Message(
                conversation_id=second.id,
                mode=TutorMode.QUICK_QA,
                role=MessageRole.ASSISTANT,
                status=MessageStatus.STREAMING,
                retry_of_message_id=message.id,
            )
        )


def test_invalid_quiz_approval_and_provenance_redaction(postgres):
    database, _, _ = postgres
    with database.SessionLocal.begin() as session:
        job = QuizJob(class_id=uuid4(), school_id=uuid4(), requested_by=uuid4(), spec_json={})
        session.add(job)
        session.flush()
    with pytest.raises(IntegrityError), database.SessionLocal.begin() as session:
        session.add(
            QuizItemDraft(
                quiz_job_id=job.id,
                slot_id="slot",
                status=DraftStatus.ACCEPTED,
                level="biet",
                item_json={"item": "unreviewed"},
            )
        )

    digest = sha256(b"fixture").hexdigest()
    with database.SessionLocal.begin() as session:
        save_provenance(
            session,
            [
                {
                    "task": "qa.quick",
                    "task_version": "qa-quick-1",
                    "attempt": 1,
                    "outcome": "rejected",
                    "prompt_sha256": digest,
                    "evidence_sha256": digest,
                    "flags": ["private chat"],
                    "error_code": "secret token",
                    "raw_response_sha256": "raw response",
                    "prompt": "private",
                    "completion_tokens": 5,
                    "queue_wait_seconds": 0.03,
                    "sampling": {"seed": 4},
                }
            ],
        )
    with database.SessionLocal() as session:
        saved = session.scalars(select(GenerationProvenance)).one()
        assert saved.flags_json == ["unclassified"] and saved.error_code == "unclassified"
        assert saved.raw_response_sha256 is None
        assert saved.prompt_sha256 == digest and saved.seed == 4 and saved.waited_ms == 30


@pytest.fixture
def fixture_encoder():
    numpy = pytest.importorskip("numpy")

    class Counter:
        identity: ClassVar = {"unit": "tokens", "kind": "test"}

        def count(self, value):
            return len(value.split())

    class Encoder:
        identity: ClassVar = {"kind": "test"}
        counter = Counter()

        def encode(self, values, **kwargs):
            return numpy.tile(numpy.float32([1, 0]), (len(values), 1)), {}

    return Encoder()


def test_failed_and_stale_index_builds_never_replace_ready_generation(
    postgres, tmp_path, fixture_encoder
):
    database, _, _ = postgres
    source = TextDocument("textbook", "# Chapter\n\nPlants convert light into chemical energy.")
    digest = sha256(source.text.encode()).hexdigest()
    version, first, next_generation, failed = (uuid4() for _ in range(4))
    for generation in (first, next_generation):
        build_corpus([source], tmp_path / str(generation), encoder=fixture_encoder)
    (tmp_path / str(failed)).mkdir()

    def publish(generation, previous):
        with database.SessionLocal.begin() as session:
            publish_generation(
                session,
                artifact_root=tmp_path,
                document_version_id=version,
                generation_id=generation,
                source_id=source.source_id,
                source_sha256=digest,
                expected_generation_id=previous,
                encoder=fixture_encoder,
            )

    publish(first, None)
    with pytest.raises(AppError):
        publish(failed, first)
    with database.SessionLocal.begin() as session:
        record_failed_build(session, version, digest)
        assert session.get(IndexedDocumentVersion, version).corpus_generation_id == first
    publish(next_generation, first)
    publish(next_generation, first)  # A retry of the same publication is idempotent.
    with pytest.raises(AppError):
        publish(first, None)
    with database.SessionLocal() as session:
        index = session.get(IndexedDocumentVersion, version)
        assert index.corpus_generation_id == next_generation
        assert Path(index.artifact_path).is_dir()


def test_stopping_stream_never_runs_the_producer(postgres, service_auth):
    database, _, _ = postgres
    user = CurrentUser(id=uuid4(), school_id=uuid4(), status="ACTIVE", roles=("STUDENT",))
    settings = service_auth.settings(
        core_api_url="http://core.test",
        learning_mode="http",
        learning_api_url="http://learning.test",
    )
    with database.SessionLocal.begin() as session:
        conversation = Conversation(
            user_id=user.id,
            school_id=user.school_id,
            class_id=uuid4(),
            title="Test",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conversation)
        session.flush()

    snapshot = GrantSnapshot(
        class_id=conversation.class_id,
        school_id=user.school_id,
        grants=(),
    )
    document = LocalDevDocumentClient({(user.school_id, conversation.class_id): snapshot}, {})

    def upstream(request):
        if request.url.host == "learning.test":
            return httpx.Response(200, json={"policy": "ALLOW", "reason": "NO_ACTIVE_ASSESSMENT"})
        return httpx.Response(
            200,
            json={"allowed": True},
        )

    calls = []

    def generate(*args):
        calls.append(args)
        return TurnResult(rendered={"status": "insufficient_evidence", "claims": []})

    async def run():
        runtime = RagRuntime(settings)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
                core, learning = CoreClient(http, settings), HttpLearningClient(http, settings)
                correlation = str(uuid4())
                chunks = stream_turn(
                    database,
                    runtime,
                    core,
                    document,
                    learning,
                    user,
                    conversation.id,
                    "Test turn",
                    TutorMode.QUICK_QA,
                    correlation,
                    generate,
                )
                announcement = (await anext(chunks)).decode()
                message_id = json.loads(announcement.split("data: ", 1)[1])["message_id"]
                assert await stop_turn(
                    core,
                    user,
                    conversation,
                    UUID(message_id),
                    correlation,
                    database,
                    runtime.cancellations,
                )
                remaining = [chunk async for chunk in chunks]
                assert len(remaining) == 1 and b'"status":"STOPPED"' in remaining[0]
        finally:
            await runtime.close()

    asyncio.run(run())
    assert not calls


def test_unexpected_stream_failure_is_terminal_and_logs_safe_stage(postgres, service_auth, caplog):
    database, _, _ = postgres
    user = CurrentUser(id=uuid4(), school_id=uuid4(), status="ACTIVE", roles=("STUDENT",))
    settings = service_auth.settings(
        core_api_url="http://core.test",
        learning_mode="http",
        learning_api_url="http://learning.test",
    )
    with database.SessionLocal.begin() as session:
        conversation = Conversation(
            user_id=user.id,
            school_id=user.school_id,
            class_id=uuid4(),
            title="Test",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conversation)
        session.flush()

    snapshot = GrantSnapshot(class_id=conversation.class_id, school_id=user.school_id, grants=())
    document = LocalDevDocumentClient({(user.school_id, conversation.class_id): snapshot}, {})

    def upstream(request):
        if request.url.host == "learning.test":
            return httpx.Response(200, json={"policy": "ALLOW", "reason": "NO_ACTIVE_ASSESSMENT"})
        return httpx.Response(200, json={"allowed": True})

    def generate(*args):
        raise RuntimeError("sensitive provider detail must not be logged")

    async def run():
        runtime = RagRuntime(settings)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
                core, learning = CoreClient(http, settings), HttpLearningClient(http, settings)
                chunks = stream_turn(
                    database,
                    runtime,
                    core,
                    document,
                    learning,
                    user,
                    conversation.id,
                    "Test turn",
                    TutorMode.QUICK_QA,
                    str(uuid4()),
                    generate,
                )
                announcement = (await anext(chunks)).decode()
                message_id = json.loads(announcement.split("data: ", 1)[1])["message_id"]
                terminal = [chunk async for chunk in chunks]
                assert len(terminal) == 1 and b'"status":"FAILED"' in terminal[0]
                with database.SessionLocal() as session:
                    message = session.get(Message, UUID(message_id))
                    assert message is not None and message.status == MessageStatus.FAILED
        finally:
            await runtime.close()

    asyncio.run(run())
    assert "tutor_turn_unexpected_generation_error" in caplog.text
    assert "sensitive provider detail" not in caplog.text


def test_teacher_quiz_export_fails_closed_without_core_ai_query_policy(postgres, service_auth):
    database, _, _ = postgres
    user = CurrentUser(id=uuid4(), school_id=uuid4(), status="ACTIVE", roles=("LECTURER",))
    class_id = uuid4()
    settings = service_auth.settings(
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        learning_mode="http",
        learning_api_url="http://learning.test",
    )
    calls = []

    def upstream(request):
        calls.append(request)
        return httpx.Response(200, json={"allowed": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            core = CoreClient(http, settings)
            document = LocalDevDocumentClient({}, {})
            learning = HttpLearningClient(http, settings)
            with pytest.raises(AppError) as blocked:
                await export_draft(
                    database, core, document, learning, user, class_id, uuid4(), "correlation"
                )
            assert blocked.value.status_code == 403

    asyncio.run(run())
    assert calls == []


@pytest.fixture
def http_system(postgres, tmp_path, fixture_encoder, monkeypatch, service_auth):
    secret = "test-core-jwt-secret-with-more-than-32"
    school, klass, student, teacher, admin, version, generation, receipt = (
        uuid4() for _ in range(8)
    )
    source = TextDocument(str(version), "# Chapter\n\nPlants convert light into chemical energy.")
    build_corpus([source], tmp_path / str(generation), encoder=fixture_encoder)
    with postgres[0].SessionLocal.begin() as session:
        publish_generation(
            session,
            artifact_root=tmp_path,
            document_version_id=version,
            generation_id=generation,
            source_id=source.source_id,
            source_sha256=sha256(source.text.encode()).hexdigest(),
            expected_generation_id=None,
            encoder=fixture_encoder,
        )
    flags = {"assessment": False, "document_down": False, "revoked": False, "learning_down": False}
    relevant = {
        "document_id": str(uuid4()),
        "document_version_id": str(version),
        "source_id": source.source_id,
        "index_ref": str(generation),
    }
    roles = {student: "STUDENT", teacher: "LECTURER", admin: "ADMIN"}
    now = int(datetime.now(UTC).timestamp())
    by_token = {
        jwt.encode(
            {"sub": str(user), "roles": [role], "session_version": 1, "iat": now, "exp": now + 300},
            secret,
            algorithm="HS256",
        ): user
        for user, role in roles.items()
    }
    headers = {
        roles[user]: {"Authorization": f"Bearer {token}"} for token, user in by_token.items()
    }
    exported = []

    def upstream(request):
        path = request.url.path
        if request.url.host == "document.test":
            if flags["document_down"]:
                return httpx.Response(503)
            if path == f"/internal/v1/classrooms/{klass}/rag-scope":
                return httpx.Response(
                    200,
                    json={
                        "classroom_id": str(klass),
                        "documents": [] if flags["revoked"] else [
                            {
                                "document_id": relevant["document_id"],
                                "version_id": relevant["document_version_id"],
                                "index_ref": relevant["index_ref"],
                            }
                        ],
                    },
                )
            if path == "/internal/v1/rag-scope/validate":
                body = json.loads(request.content)
                return httpx.Response(
                    200,
                    json={
                        "valid": not flags["revoked"],
                        "invalid_documents": body["documents"] if flags["revoked"] else [],
                    },
                )
            raise AssertionError(f"Unexpected Document request: {path}")
        if request.url.host == "learning.test":
            if flags["learning_down"]:
                return httpx.Response(503)
            if path == "/internal/v1/assessment-policy/check":
                return httpx.Response(
                    200,
                    json={
                        "policy": "BLOCK" if flags["assessment"] else "ALLOW",
                        "reason": "ACTIVE_ASSESSMENT" if flags["assessment"] else "NO_ACTIVE_ASSESSMENT",
                    },
                )
            exported.append(request.headers["Idempotency-Key"])
            return httpx.Response(
                201,
                json={
                    "school_id": str(school),
                    "class_id": str(klass),
                    "idempotency_key": exported[-1],
                    "learning_item_id": str(receipt),
                },
            )
        if path == "/internal/v1/auth/introspect":
            token = json.loads(request.content)["access_token"]
            user = by_token[token]
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "sub": str(user),
                    "roles": [roles[user]],
                    "school_id": str(school),
                },
            )
        if path == "/internal/v1/authorization/check":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "allowed": body["resource_id"] == str(klass)
                    and body["user_id"] != str(admin)
                },
            )
        if path == "/api/v1/users/me":
            user = by_token[request.headers["Authorization"].split(" ", 1)[1]]
            return httpx.Response(
                200,
                json={
                    "id": str(user),
                    "school_id": str(school),
                    "roles": [roles[user]],
                    "status": "ACTIVE",
                },
            )
        assert path == f"/api/v1/classes/{klass}"
        return httpx.Response(
            200,
            json={
                "id": str(klass),
                "school_id": str(school),
                "status": "ACTIVE",
                "grade_level": 8,
            },
        )

    settings = service_auth.settings(
        core_api_url="http://core.test",
        ai_index_root=tmp_path,
        document_mode="http",
        document_api_url="http://document.test",
        learning_mode="http",
        learning_api_url="http://learning.test",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        from app.integrations.document_client import HttpDocumentClient

        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        monkeypatch.setattr(app.state, "core", CoreClient(http, settings))
        monkeypatch.setattr(app.state, "document", HttpDocumentClient(http, settings))
        monkeypatch.setattr(app.state, "learning", HttpLearningClient(http, settings))
        runtime = app.state.runtime
        monkeypatch.setattr(runtime, "encoder", lambda: fixture_encoder)
        try:
            yield SimpleNamespace(
                client=client,
                runtime=runtime,
                headers=headers,
                flags=flags,
                klass=klass,
                teacher=teacher,
                version=version,
                document_id=UUID(relevant["document_id"]),
                generation=generation,
                school=school,
                database=postgres[0],
                encoder=fixture_encoder,
                exported=exported,
                receipt=receipt,
            )
        finally:
            client.portal.call(http.aclose)


def test_tutor_api_sse_checks_learning_scope_and_history(http_system, monkeypatch):
    test = http_system
    student, teacher = test.headers["STUDENT"], test.headers["LECTURER"]

    def run(spec, task, evidence, **_):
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
        assert task["grade"] == 8
        assert {item["record"]["source_id"] for item in evidence} == {str(test.version)}
        quote = "Plants convert light into chemical energy."
        citation = {
            "source_id": str(test.version),
            "quote": quote,
            "source_spans": quote_spans(evidence[0], quote),
        }
        if spec.name == "qa.quick":
            value = {
                "status": "answered",
                "claims": [
                    {"text": "Plants use light.", "basis": "source", "evidence": [citation]},
                ],
            }
        else:
            assert spec.name == "qa.step_plan"
            value = {
                "status": "planned",
                "problem": "Plants",
                "final_answer": "protected-plan",
                "steps": [
                    {
                        "goal": "Plants",
                        "expected": "light",
                        "hint": "Think about light.",
                        "hint_more": "Consider sunlight.",
                        "evidence": [citation],
                    }
                ],
            }
        return TaskResult(spec.name, spec.version, ok=True, value=value)

    monkeypatch.setattr(test.runtime, "pipeline", lambda: SimpleNamespace(run=run))
    config_path = f"/api/v1/classes/{test.klass}/tutor/config"
    assert test.client.get(config_path, headers=teacher).status_code == 403
    assert (
        test.client.put(
            config_path,
            headers=teacher,
            json={
                "expected_version": None,
                "allow_general_knowledge": False,
                "hint_reveal_after": 2,
                "allow_solution_reveal": False,
                "guidance_level": "balanced",
                "max_answer_words": 100,
            },
        ).status_code
        == 403
    )
    assert test.client.get(config_path, headers=student).status_code == 403

    conversations = f"/api/v1/classes/{test.klass}/tutor/conversations"
    response = test.client.post(conversations, headers=student, json={"title": "Biology"})
    assert response.status_code == 201
    conversation_id = response.json()["id"]
    assert test.client.get(conversations, headers=student).json()[0]["id"] == conversation_id
    path = f"/api/v1/tutor/conversations/{conversation_id}/messages"
    test.flags["assessment"] = True
    response = test.client.post(path, headers=student, json={"text": "What do plants use?"})
    assert response.status_code == 403
    assert test.client.get(path, headers=student).json() == []
    test.flags["assessment"] = False

    def send(payload):
        response = test.client.post(path, headers=student, json=payload)
        assert response.status_code == 200
        assert response.headers["Content-Type"].startswith("text/event-stream")
        start, final = (
            json.loads(frame.split("data: ", 1)[1]) for frame in response.text.strip().split("\n\n")
        )
        assert start["message_id"] == final["id"]
        return final

    completed = send({"text": "What do plants use?"})
    assert completed["status"] == "COMPLETED"
    location = completed["rendered"]["claims"][0]["citations"][0]["location"]
    assert "page" not in location
    assert location["document_name"] == "Tài liệu lớp học"
    assert (
        send({"text": "What do plants use?", "mode": "STEP_BY_STEP"})["rendered"]["step"]["step"]
        == 1
    )
    assert (
        "Consider sunlight"
        in send({"operation": "HINT", "mode": "STEP_BY_STEP"})["rendered"]["claims"][0]["text"]
    )
    assert test.client.get(path, headers=test.headers["ADMIN"]).status_code == 404
    test.flags["revoked"] = True
    masked = test.client.get(path, headers=student).text
    assert "source_access_revoked" in masked
    assert "chemical energy" not in masked and "Consider sunlight" not in masked
    test.flags["learning_down"] = True
    assert test.client.post(path, headers=student, json={"text": "More?"}).status_code == 503
    test.flags["document_down"] = True
    assert test.client.get(path, headers=student).status_code == 200


def test_learning_owned_generation_job_is_postgres_durable_and_source_scoped(
    http_system, service_auth
):
    test = http_system
    legacy_path = f"/api/v1/classes/{test.klass}/quiz/jobs"
    assert test.client.post(legacy_path, headers=test.headers["LECTURER"]).status_code == 404

    local_job_id = uuid4()
    document_reference = {
        "document_id": str(test.document_id),
        "version_id": str(test.version),
        "index_ref": str(test.generation),
    }
    payload = {
        "job_id": str(local_job_id),
        "classroom_id": str(test.klass),
        "school_id": str(test.school),
        "requested_by": str(test.teacher),
        "grade_level": 8,
        "question_count": 1,
        "question_types": ["SINGLE_CHOICE"],
        "difficulty": "biet",
        "topic": "Plants",
        "document_version_ids": [str(test.version)],
        "document_sources": [document_reference],
    }
    submit_headers = {
        "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    path = "/internal/v1/question-generation-jobs"
    submit = test.client.post(path, headers=submit_headers, json=payload)
    assert submit.status_code == 202
    remote_id = submit.json()["ai_job_id"]
    replay = test.client.post(path, headers=submit_headers, json=payload)
    assert replay.status_code == 202 and replay.json()["ai_job_id"] == remote_id
    conflict = test.client.post(
        path, headers=submit_headers, json={**payload, "topic": "Different payload"}
    )
    assert conflict.status_code == 409

    status_headers = {
        "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:status'})}"
    }
    status = test.client.get(f"{path}/{remote_id}", headers=status_headers)
    assert status.status_code == 200
    assert status.json() == {
        "ai_job_id": remote_id,
        "status": LearningAIJobStatus.ACCEPTED,
        "result": None,
        "error_code": None,
    }
    with test.database.SessionLocal() as session:
        job = session.get(LearningAIJob, UUID(remote_id))
        quiz_job = session.get(QuizJob, UUID(remote_id))
    assert job is not None and job.local_job_id == local_job_id
    assert job.idempotency_key == str(local_job_id)
    assert quiz_job is not None and quiz_job.status.value == "QUEUED"

    test.flags["revoked"] = True
    revoked_job_id = uuid4()
    revoked = test.client.post(
        path,
        headers={
            "Authorization": f"Bearer {service_auth.token('learning', {'ai:question-generation:submit'})}",
            "Idempotency-Key": str(revoked_job_id),
        },
        json={**payload, "job_id": str(revoked_job_id)},
    )
    assert revoked.status_code == 403


def test_deferred_build_lease_expires_and_rejects_stale_completion(postgres):
    from datetime import timedelta

    database, _, _ = postgres
    doc, version = uuid4(), uuid4()
    with database.SessionLocal.begin() as session:
        record_rebuild_needed(session, version, "1" * 64, document_id=doc)
    first = claim_rebuild(database, 60)
    assert first[:2] == (doc, version)
    assert claim_rebuild(database, 60) is None
    with database.SessionLocal.begin() as session:
        session.get(IndexedDocumentVersion, version).retry_after = datetime.now(UTC) - timedelta(
            seconds=1
        )
    second = claim_rebuild(database, 60)
    assert second[:2] == (doc, version) and second[2] != first[2]
    finish_unbuildable(database, version, first[2], "INDEX_EMPTY_SOURCE")
    with database.SessionLocal() as session:
        assert session.get(IndexedDocumentVersion, version).error_code == "INDEX_NEEDS_REBUILD"
    finish_unbuildable(database, version, second[2], "INDEX_SOURCE_UNAVAILABLE")
    assert claim_rebuild(database, 60) is None
    with database.SessionLocal() as session:
        assert session.get(IndexedDocumentVersion, version).error_code == "INDEX_SOURCE_UNAVAILABLE"
