import asyncio
import logging
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.common.auth import get_current_user, verify_internal_service_key
from app.common.errors import AppError
from app.common.logging import RedactionFilter
from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.http import request_model
from app.main import create_app
from app.runtime.rag_runtime import RagRuntime


class _ReadyResponse(BaseModel):
    ready: bool


def test_idempotent_dependency_read_retries_one_timeout():
    attempts = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("cold start", request=request)
        return httpx.Response(200, json={"ready": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await request_model(
                client,
                "https://core.example",
                "/internal/v1/check",
                _ReadyResponse,
                headers={},
                retry_transient=True,
            )

    result = asyncio.run(run())
    assert result.ready is True
    assert attempts == 2


def test_dependency_read_does_not_retry_without_explicit_opt_in():
    attempts = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("cold start", request=request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await request_model(
                client,
                "https://core.example",
                "/internal/v1/check",
                _ReadyResponse,
                headers={},
            )

    with pytest.raises(AppError) as raised:
        asyncio.run(run())
    assert raised.value.status_code == 503
    assert attempts == 1


def test_idempotent_dependency_read_retries_one_503_response():
    attempts = 0

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        status = 503 if attempts == 1 else 200
        return httpx.Response(status, json={"ready": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await request_model(
                client,
                "https://core.example",
                "/internal/v1/check",
                _ReadyResponse,
                headers={},
                retry_transient=True,
            )

    result = asyncio.run(run())
    assert result.ready is True
    assert attempts == 2


def test_health_and_correlation(monkeypatch):
    app = create_app(Settings(ai_database_url=None))
    correlation_id = str(uuid4())
    with TestClient(app) as client:
        response = client.get(
            "/health/live",
            headers={"X-Correlation-ID": correlation_id, "Origin": "http://localhost:3000"},
        )
        assert response.json() == {"status": "live"}
        assert response.headers["X-Correlation-ID"] == correlation_id
        assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
        assert response.headers["Access-Control-Expose-Headers"] == "X-Correlation-ID"
        response = client.get("/health/ready")
        assert response.status_code == 503
        err = response.json()["error"]
        assert err["code"] == "SERVICE_UNAVAILABLE"
        assert err["correlation_id"] == response.headers["X-Correlation-ID"]

        class ConnectedDatabase:
            def ping(self):
                pass

        monkeypatch.setattr(app.state, "database", ConnectedDatabase())
        result = client.get("/health/ready").json()
        assert result["db"] == "connected" and result["llama"] == "disabled"
        assert result["scheduler"]["slots"] == 1

        def unavailable():
            raise SQLAlchemyError("private connection info")

        monkeypatch.setattr(app.state.database, "ping", unavailable)
        assert client.get("/health/ready").status_code == 503


def test_errors_omit_private_input_and_keep_cors():
    app = create_app(Settings())

    @app.get("/validation")
    async def validation(id: UUID):
        return {"id": id}

    @app.get("/unexpected")
    async def unexpected():
        raise RuntimeError("private content")

    @app.get("/internal-key", dependencies=[Depends(verify_internal_service_key)])
    async def internal_key():
        return {"ok": True}

    with TestClient(app) as client:
        for path, status, code in [
            ("/validation?id=private%20content", 422, "VALIDATION_ERROR"),
            ("/unexpected", 500, "INTERNAL_ERROR"),
            ("/missing", 404, "NOT_FOUND"),
            ("/internal-key", 503, "SERVICE_UNAVAILABLE"),
        ]:
            response = client.get(
                path,
                headers={"Origin": "http://localhost:3000", "X-Correlation-ID": "private content"},
            )
            assert response.status_code == status
            assert response.json()["error"]["code"] == code
            assert "private content" not in response.text
            assert UUID(response.headers["X-Correlation-ID"])
            assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"


def test_log_filter_discards_chat_and_erases_exception_data():
    redact = RedactionFilter()
    access = logging.LogRecord("uvicorn.access", 20, "", 0, "quote in path", (), None)
    assert not redact.filter(access)
    arbitrary = logging.LogRecord("app.ai", 40, "", 0, "private question", (), None)
    assert not redact.filter(arbitrary)
    allowed = logging.LogRecord(
        "app.ai",
        40,
        "",
        0,
        "request_failed",
        ("token",),
        (RuntimeError, RuntimeError("quote"), None),
    )
    assert redact.filter(allowed)
    assert allowed.getMessage() == "request_failed"
    assert allowed.exc_info is None
    assert allowed.safe_suffix == ""


def test_worker_failures_log_the_error_class_but_never_its_message():
    from app.common.logging import error_fields

    redact = RedactionFilter()
    formatter = logging.Formatter("%(levelname)s %(message)s%(safe_suffix)s")
    failure = KeyError("câu hỏi riêng của học sinh")
    record = logging.LogRecord("app.ai", 40, "", 0, "worker_cycle_failed", (), None)
    record.__dict__.update(error_fields(failure))
    assert redact.filter(record)
    assert formatter.format(record) == "ERROR worker_cycle_failed error_type=KeyError"

    busy = logging.LogRecord("app.ai", 40, "", 0, "worker_cycle_failed", (), None)
    busy.__dict__.update(error_fields(AppError(503)))
    assert redact.filter(busy)
    assert formatter.format(busy).endswith("error_type=AppError status=503")

    tutor_failure = logging.LogRecord("app.ai", 30, "", 0, "tutor_turn_failed", (), None)
    tutor_failure.__dict__.update(error_fields(AppError(403)))
    tutor_failure.failure_stage = "citation_enrichment"
    assert redact.filter(tutor_failure)
    assert formatter.format(tutor_failure) == (
        "WARNING tutor_turn_failed error_type=AppError status=403 stage=citation_enrichment"
    )

    startup_failure = logging.LogRecord("app.ai", 40, "", 0, "startup_failed", (), None)
    startup_failure.error_type = "ValueError"
    startup_failure.failure_stage = "startup_budget"
    assert redact.filter(startup_failure)
    assert formatter.format(startup_failure) == (
        "ERROR startup_failed error_type=ValueError stage=startup_budget"
    )

    forged_stage = logging.LogRecord("app.ai", 30, "", 0, "tutor_turn_failed", (), None)
    forged_stage.error_type = "RuntimeError"
    forged_stage.failure_stage = "generation student question"
    assert redact.filter(forged_stage)
    assert formatter.format(forged_stage) == "WARNING tutor_turn_failed error_type=RuntimeError"

    # A forged type name cannot smuggle text into the log line.
    forged = logging.LogRecord("app.ai", 40, "", 0, "worker_cycle_failed", (), None)
    forged.error_type = "KeyError private text"
    assert redact.filter(forged)
    assert formatter.format(forged) == "ERROR worker_cycle_failed"


def test_ingestion_logs_only_allowlisted_stage_events_without_source_content():
    redact = RedactionFilter()
    formatter = logging.Formatter("%(levelname)s %(message)s")
    events = (
        "ingestion_source_retry",
        "ingestion_source_dependency_retry",
        "ingestion_index_dependency_retry",
        "ingestion_canonical_quality_formula_rejected",
        "ingestion_canonical_quality_text_confidence_rejected",
    )
    for event in events:
        record = logging.LogRecord("app.ai", 30, "", 0, event, (), None)
        assert redact.filter(record)
        assert formatter.format(record) == f"WARNING {event}"
    forged = logging.LogRecord("app.ai", 30, "", 0, "private source text", (), None)
    assert not redact.filter(forged)


def test_internal_summary_checks_its_key_and_suppresses_small_topics():
    default_app = create_app(Settings(ai_analytics_service_secret="analytics-test-key"))
    klass = str(uuid4())
    with TestClient(default_app) as default_client:
        assert (
            default_client.post(
                f"/internal/v1/classes/{klass}/tutor/topic-summary",
                json={"school_id": str(uuid4()), "rows": []},
                headers={"X-Service-Key": "analytics-test-key"},
            ).status_code
            == 404
        )
    app = create_app(
        Settings(
            ai_internal_service_secret="index-test-key",
            ai_analytics_service_secret="analytics-test-key",
            ai_legacy_topic_summary_enabled=True,
        )
    )
    school, large, small = (str(uuid4()) for _ in range(3))
    rows = [
        {"class_id": klass, "school_id": school, "student_id": str(uuid4()), "topic_id": topic}
        for topic in [large] * 5 + [small] * 4
    ]
    path = f"/internal/v1/classes/{klass}/tutor/topic-summary"
    with TestClient(app) as client:
        body = {"school_id": school, "rows": rows}
        assert client.post(path, json=body).status_code == 401
        assert (
            client.post(
                path,
                json=body,
                headers={"X-Service-Key": "index-test-key"},
            ).status_code
            == 401
        )
        headers = {"X-Service-Key": "analytics-test-key"}
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200
        assert response.json() == [{"topic_id": large, "students": 5}]
        assert response.headers["Cache-Control"] == "no-store"
        rows[0]["class_id"] = str(uuid4())
        assert client.post(path, json=body, headers=headers).status_code == 422
        paths = client.get("/openapi.json").json()["paths"]
        assert (
            "text/event-stream"
            in paths["/api/v1/tutor/conversations/{conversation_id}/messages"]["post"]["responses"][
                "200"
            ]["content"]
        )


def test_jwt_requires_live_core_session_and_uses_current_roles(monkeypatch, ai_service_auth):
    import json as json_mod

    settings = Settings(
        core_service_key="core-test-key",
        ai_internal_service_secret="internal-test-key",
        **ai_service_auth,
    )
    app = create_app(settings)
    user_id, school_id = uuid4(), uuid4()
    valid_token = "opaque-or-jwt-access-token"
    core_calls = []

    def core(request):
        core_calls.append(request)
        assert request.url.path == "/internal/v1/auth/introspect"
        assert "X-Service-Key" not in request.headers
        claims = jwt.decode(
            request.headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        assert claims["aud"] == "core"
        assert claims["scope"] == ["core:auth:introspect"]
        body = json_mod.loads(request.content)
        if body["access_token"] != valid_token or len(core_calls) >= 2:
            return httpx.Response(200, json={"active": False})
        return httpx.Response(
            200,
            json={
                "active": True,
                "sub": str(user_id),
                "school_id": str(school_id),
                "roles": ["STUDENT"],
            },
        )

    @app.get("/actor")
    async def actor(user: Annotated[CurrentUser, Depends(get_current_user)]):
        return user

    @app.get("/internal-key", dependencies=[Depends(verify_internal_service_key)])
    async def internal_key():
        return {"ok": True}

    with TestClient(app) as client:
        upstream = httpx.AsyncClient(transport=httpx.MockTransport(core))
        monkeypatch.setattr(app.state, "core", CoreClient(upstream, settings))
        try:
            assert client.get("/actor").status_code == 401
            assert client.get("/actor", headers={"Authorization": "Bearer    "}).status_code == 401
            assert not core_calls
            assert (
                client.get("/actor", headers={"Authorization": f"Bearer {valid_token}"})
                .json()["roles"]
                == ["STUDENT"]
            )
            assert client.get("/actor", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 401
            assert (
                client.get("/internal-key", headers={"X-Service-Key": "wrong"}).status_code == 401
            )
            assert (
                client.get(
                    "/internal-key", headers={"X-Service-Key": "internal-test-key"}
                ).status_code
                == 200
            )
        finally:
            client.portal.call(upstream.aclose)

    missing_key_app = create_app(Settings(core_service_key=None))

    @missing_key_app.get("/actor")
    async def actor_no_key(user: Annotated[CurrentUser, Depends(get_current_user)]):
        return user

    with TestClient(missing_key_app) as client:
        assert client.get("/actor", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 503


@pytest.mark.parametrize(
    ("code", "body", "is_ready"),
    [
        (200, {"status": "ok"}, True),
        (200, {"status": "loading model"}, False),
        (503, {"status": "loading model"}, False),
    ],
)
def test_llama_probe(code, body, is_ready):
    from app.common.errors import AppError

    def server(request):
        assert request.url.path == "/health"
        return httpx.Response(code, json=body)

    async def run():
        runtime = RagRuntime(
            Settings(
                llama_mode="local",
                llama_model_path="test.gguf",
                llama_server_path="llama-server",
                llama_model_repo="fixture",
                llama_model_revision="fixture",
                llama_model_variant="fixture",
                llama_model_sha256="a" * 64,
            )
        )
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
                if is_ready:
                    assert await runtime.probe_llama(client) == "connected"
                else:
                    with pytest.raises(AppError) as error:
                        await runtime.probe_llama(client)
                    assert error.value.status_code == 503
        finally:
            await runtime.close()

    asyncio.run(run())
