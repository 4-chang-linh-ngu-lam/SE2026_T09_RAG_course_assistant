import json
from uuid import uuid4

import httpx
import pytest

from learning_service.ai_client import (
    AIClientUnavailable,
    AIJobKind,
    AIJobState,
    AIRequestRejected,
    LearningAIClient,
)
from learning_service.config import Settings


def configuration():
    return Settings(
        environment="testing",
        ai_mode="http",
        ai_api_url="http://ai:8400",
        service_jwt_identity="learning",
        service_jwt_private_key_file="test-signing-key.pem",
    )


def test_question_generation_uses_learning_service_jwt_and_stable_idempotency_key():
    local_job_id = uuid4()
    correlation_id = uuid4()
    requests = []
    claims = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            202,
            headers={"X-Correlation-ID": str(correlation_id)},
            json={"ai_job_id": "remote-job-1"},
        )

    def issue(_configuration, *, audience, scopes):
        claims.append((audience, scopes))
        return "signed-service-jwt"

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = LearningAIClient(configuration(), client=http, token_issuer=issue)
    result = client.submit_or_poll(
        local_job_id=local_job_id,
        kind=AIJobKind.QUESTION_GENERATION,
        payload={"question_count": 2},
        remote_job_id=None,
        correlation_id=correlation_id,
    )

    request = requests[0]
    assert request.method == "POST"
    assert request.url.path == "/internal/v1/question-generation-jobs"
    assert request.headers["Authorization"] == "Bearer signed-service-jwt"
    assert "X-Service-Key" not in request.headers
    assert request.headers["Idempotency-Key"] == str(local_job_id)
    assert json.loads(request.content)["job_id"] == str(local_job_id)
    assert json.loads(request.content)["question_count"] == 2
    assert claims == [("ai", {"ai:question-generation:submit"})]
    assert result.remote_job_id == "remote-job-1"
    assert result.status == AIJobState.ACCEPTED
    http.close()


def test_unknown_ai_submit_outcome_retries_same_idempotency_identity():
    local_job_id = uuid4()
    correlation_id = uuid4()
    idempotency_headers = []

    def handler(request):
        idempotency_headers.append(request.headers["Idempotency-Key"])
        raise httpx.ConnectTimeout("unknown remote outcome")

    client = LearningAIClient(
        configuration(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        token_issuer=lambda *_args, **_kwargs: "signed-service-jwt",
    )
    for _ in range(2):
        with pytest.raises(AIClientUnavailable):
            client.submit_or_poll(
                local_job_id=local_job_id,
                kind=AIJobKind.ESSAY_GRADING,
                payload={"essay_item_ids": []},
                remote_job_id=None,
                correlation_id=correlation_id,
            )
    assert idempotency_headers == [str(local_job_id), str(local_job_id)]
    client.close()


def test_conflicting_ai_idempotency_response_is_not_treated_as_success():
    correlation_id = uuid4()
    client = LearningAIClient(
        configuration(),
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _request: httpx.Response(409))
        ),
        token_issuer=lambda *_args, **_kwargs: "signed-service-jwt",
    )
    with pytest.raises(AIRequestRejected):
        client.submit_or_poll(
            local_job_id=uuid4(),
            kind=AIJobKind.ESSAY_GRADING,
            payload={"essay_item_ids": []},
            remote_job_id=None,
            correlation_id=correlation_id,
        )
    client.close()


def test_grading_job_status_poll_uses_status_scope_and_pins_remote_identity():
    local_job_id = uuid4()
    correlation_id = uuid4()
    claims = []

    def handler(request):
        assert request.method == "GET"
        assert request.url.path.endswith("/remote-job")
        assert not request.url.params
        return httpx.Response(
            200,
            headers={"X-Correlation-ID": str(correlation_id)},
            json={
                "ai_job_id": "remote-job",
                "status": "SUCCEEDED",
                "result": {"suggestions": [], "teacher_confirmation_required": True},
                "error_code": None,
            },
        )

    client = LearningAIClient(
        configuration(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        token_issuer=lambda _config, *, audience, scopes: claims.append((audience, scopes)) or "jwt",
    )
    result = client.submit_or_poll(
        local_job_id=local_job_id,
        kind=AIJobKind.ESSAY_GRADING,
        payload={},
        remote_job_id="remote-job",
        correlation_id=correlation_id,
    )
    assert result.status == AIJobState.SUCCEEDED
    assert claims == [("ai", {"ai:grading:status"})]
    client.close()
