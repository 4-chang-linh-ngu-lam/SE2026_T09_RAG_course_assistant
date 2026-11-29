from uuid import uuid4

from fastapi.testclient import TestClient

from learning_service.main import app


def test_public_learning_routes_require_core_identity():
    with TestClient(app) as client:
        response = client.get(f"/api/v1/classrooms/{uuid4()}/questions")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert response.headers["X-Correlation-ID"]


def test_internal_d6_route_requires_service_jwt():
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/assessment-policy/check",
            json={"user_id": str(uuid4()), "classroom_id": str(uuid4()), "action": "AI_TUTOR"},
        )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
