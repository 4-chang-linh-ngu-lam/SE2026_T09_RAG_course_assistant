import asyncio
from uuid import uuid4

import httpx
import pytest

from learning_service.config import Settings
from learning_service.document_source_client import (
    DocumentSourceReference,
    DocumentSourceUnavailable,
    LearningDocumentSourceClient,
)


def configuration():
    return Settings(
        environment="testing",
        document_api_url="http://document:8100",
        service_jwt_identity="learning",
        service_jwt_private_key_file="test-signing-key.pem",
    )


def test_learning_source_validation_uses_document_audience_scopes_and_exact_active_ref():
    classroom_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    correlation_id = uuid4()
    index_ref = "published-index-v1"
    calls = []
    issued = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                headers={"X-Correlation-ID": str(correlation_id)},
                json={
                    "classroom_id": str(classroom_id),
                    "documents": [
                        {
                            "document_id": str(document_id),
                            "version_id": str(version_id),
                            "index_ref": index_ref,
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            headers={"X-Correlation-ID": str(correlation_id)},
            json={"valid": True, "invalid_documents": []},
        )

    def issue(_configuration, *, audience, scopes):
        issued.append((audience, scopes))
        return "learning-service-jwt"

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = LearningDocumentSourceClient(configuration(), client=http, token_issuer=issue)
    references = [
        DocumentSourceReference(
            document_id=document_id,
            version_id=version_id,
            index_ref=index_ref,
        )
    ]
    assert asyncio.run(client.validate_references(classroom_id, references, correlation_id))
    assert [call.url.path for call in calls] == [
        f"/internal/v1/classrooms/{classroom_id}/rag-scope",
        "/internal/v1/rag-scope/validate",
    ]
    assert all(call.headers["Authorization"] == "Bearer learning-service-jwt" for call in calls)
    assert all("X-Service-Key" not in call.headers for call in calls)
    assert issued == [
        ("document", {"document:rag_scope:read"}),
        ("document", {"document:rag_scope:validate"}),
    ]
    asyncio.run(http.aclose())


def test_document_source_validation_fails_closed_on_correlation_mismatch():
    classroom_id = uuid4()
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"X-Correlation-ID": str(uuid4())},
                json={"classroom_id": str(classroom_id), "documents": []},
            )
        )
    )
    client = LearningDocumentSourceClient(
        configuration(),
        client=http,
        token_issuer=lambda *_args, **_kwargs: "learning-service-jwt",
    )
    with pytest.raises(DocumentSourceUnavailable):
        asyncio.run(client.active_scope(classroom_id, uuid4()))
    asyncio.run(http.aclose())
