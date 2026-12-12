import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from app.common.api import Actor
from app.common.auth import require_service_callers
from app.common.errors import AppError
from app.integrations.core_client import ClassAction, CoreClient, CurrentUser
from app.main import create_app


def test_user_token_is_only_accepted_after_core10_introspection(service_auth, monkeypatch):
    configuration = service_auth.settings()
    app = create_app(configuration)
    user_id, school_id = uuid4(), uuid4()
    requests = []

    def core(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/internal/v1/auth/introspect"
        assert request.method == "POST"
        assert request.headers["Authorization"].startswith("Bearer ")
        assert json.loads(request.content)["access_token"] == "opaque-user-access-token"
        return httpx.Response(
            200,
            json={
                "active": True,
                "sub": str(user_id),
                "roles": ["STUDENT"],
                "school_id": str(school_id),
            },
        )

    @app.get("/actor")
    async def actor(user: Actor):
        return user

    with TestClient(app) as client:
        upstream = httpx.AsyncClient(transport=httpx.MockTransport(core))
        monkeypatch.setattr(app.state, "core", CoreClient(upstream, configuration))
        try:
            response = client.get(
                "/actor", headers={"Authorization": "Bearer opaque-user-access-token"}
            )
            assert response.status_code == 200
            assert response.json() == {
                "id": str(user_id),
                "school_id": str(school_id),
                "roles": ["STUDENT"],
                "status": "ACTIVE",
            }
            assert len(requests) == 1
        finally:
            client.portal.call(upstream.aclose)


def test_core10_revoked_token_and_dependency_failure_fail_closed(service_auth, monkeypatch):
    configuration = service_auth.settings()
    app = create_app(configuration)

    @app.get("/actor")
    async def actor(user: Actor):
        return user

    with TestClient(app) as client, monkeypatch.context() as patch:
        def revoked(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"active": False})

        revoked_http = httpx.AsyncClient(transport=httpx.MockTransport(revoked))
        patch.setattr(app.state, "core", CoreClient(revoked_http, configuration))
        try:
            assert (
                client.get("/actor", headers={"Authorization": "Bearer revoked-token"}).status_code
                == 401
            )
        finally:
            client.portal.call(revoked_http.aclose)

        def unavailable(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        unavailable_http = httpx.AsyncClient(transport=httpx.MockTransport(unavailable))
        patch.setattr(app.state, "core", CoreClient(unavailable_http, configuration))
        try:
            assert (
                client.get("/actor", headers={"Authorization": "Bearer user-token"}).status_code
                == 503
            )
        finally:
            client.portal.call(unavailable_http.aclose)


def test_internal_service_jwt_checks_signature_audience_scope_and_caller(service_auth):
    app = create_app(service_auth.settings())
    guard = require_service_callers("ai:ingestion:submit", {"document"})

    @app.post("/internal-check", dependencies=[Depends(guard)])
    async def internal_check():
        return {"accepted": True}

    with TestClient(app) as client:
        path = "/internal-check"
        valid = service_auth.token("document", {"ai:ingestion:submit"})
        wrong_audience = service_auth.token(
            "document", {"ai:ingestion:submit"}, audience="document"
        )
        wrong_scope = service_auth.token("document", {"ai:ingestion:status"})
        wrong_caller = service_auth.token("learning", {"ai:ingestion:submit"})
        tampered = valid[:-1] + ("a" if valid[-1] != "a" else "b")

        assert client.post(path).status_code == 401
        assert client.post(path, headers={"Authorization": f"Bearer {tampered}"}).status_code == 401
        assert client.post(path, headers={"Authorization": f"Bearer {wrong_audience}"}).status_code == 401
        assert client.post(path, headers={"Authorization": f"Bearer {wrong_scope}"}).status_code == 403
        assert client.post(path, headers={"Authorization": f"Bearer {wrong_caller}"}).status_code == 403
        response = client.post(path, headers={"Authorization": f"Bearer {valid}"})
        assert response.status_code == 200
        assert response.json() == {"accepted": True}


def test_core04_uses_ai_query_and_denial_or_outage_never_grants(service_auth):
    configuration = service_auth.settings()
    user = CurrentUser(
        id=uuid4(), school_id=uuid4(), roles=("STUDENT",), status="ACTIVE"
    )
    class_id = uuid4()
    requests = []

    def denied(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/internal/v1/authorization/check"
        assert request.method == "POST"
        assert request.headers["Authorization"].startswith("Bearer ")
        assert json.loads(request.content) == {
            "user_id": str(user.id),
            "resource_type": "class",
            "resource_id": str(class_id),
            "action": "AI_QUERY",
        }
        return httpx.Response(200, json={"allowed": False})

    async def check(transport):
        async with httpx.AsyncClient(transport=transport) as client:
            core = CoreClient(client, configuration)
            return await core.check_access(class_id, user, ClassAction.USE_AI_TUTOR, "corr-id")

    decision = asyncio.run(check(httpx.MockTransport(denied)))
    assert decision.allowed is False
    assert len(requests) == 1

    def unavailable(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(AppError) as error:
        asyncio.run(check(httpx.MockTransport(unavailable)))
    assert error.value.status_code == 503
