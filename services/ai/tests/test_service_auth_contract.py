import asyncio
import json
from uuid import uuid4

import httpx
import jwt
import pytest

from app.common.errors import AppError
from app.config import Settings
from app.integrations.core_client import ClassAction, CoreClient, CurrentUser
from app.integrations.learning_client import HttpLearningClient


def _claims(request: httpx.Request) -> dict:
    assert "X-Service-Key" not in request.headers
    return jwt.decode(
        request.headers["Authorization"].removeprefix("Bearer "),
        options={"verify_signature": False},
    )


def test_core_authorization_uses_ai_query_service_jwt(ai_service_auth):
    user_id, school_id, class_id = uuid4(), uuid4(), uuid4()
    requests = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == f"/internal/v1/classes/{class_id}/access"
        assert request.url.params["user_id"] == str(user_id)
        assert request.url.params["action"] == "use_ai_tutor"
        claims = _claims(request)
        assert claims["aud"] == "core"
        assert claims["scope"] == ["core:check_access"]
        return httpx.Response(
            200,
            json={
                "allowed": True,
                "class_id": str(class_id),
                "user_id": str(user_id),
                "action": "use_ai_tutor",
                "school_id": str(school_id),
                "class_status": "ACTIVE",
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            client = CoreClient(
                http,
                Settings(core_api_url="http://core.test", **ai_service_auth),
            )
            return await client.check_access(
                class_id,
                CurrentUser(
                    id=user_id,
                    school_id=school_id,
                    roles=("STUDENT",),
                    status="ACTIVE",
                ),
                ClassAction.USE_AI_TUTOR,
                "test-correlation",
            )

    result = asyncio.run(run())
    assert result.allowed is True
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("policy", "expected_status"),
    [("ALLOW", None), ("BLOCK", 403)],
)
def test_learning_d6_policy_uses_exact_class_and_service_jwt(
    ai_service_auth, policy, expected_status
):
    user_id, classroom_id = uuid4(), uuid4()
    requests = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/internal/v1/assessment-policy/check"
        body = json.loads(request.content)
        assert body == {
            "user_id": str(user_id),
            "classroom_id": str(classroom_id),
            "action": "AI_TUTOR",
        }
        claims = _claims(request)
        assert claims["aud"] == "learning"
        assert claims["scope"] == ["learning:assessment-policy:check"]
        return httpx.Response(
            200,
            json={
                "policy": policy,
                "reason": "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS"
                if policy == "ALLOW"
                else "OFFICIAL_ASSESSMENT_IN_PROGRESS",
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            client = HttpLearningClient(
                http,
                Settings(learning_mode="http", learning_api_url="http://learning.test", **ai_service_auth),
            )
            return await client.require_tutor_available(user_id, classroom_id, "test-correlation")

    if expected_status is None:
        assert asyncio.run(run()) is None
    else:
        with pytest.raises(AppError) as error:
            asyncio.run(run())
        assert error.value.status_code == expected_status
    assert len(requests) == 1
