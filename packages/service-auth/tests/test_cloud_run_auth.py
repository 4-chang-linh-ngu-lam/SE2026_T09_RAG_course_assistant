import httpx
import pytest
from lumi_service_auth.cloud_run_auth import CloudRunIamAuth


def test_sync_cloud_run_auth_keeps_application_authorization_and_scopes_audience():
    requests = []
    fetched = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200)

    def token_fetcher(audience):
        fetched.append(audience)
        return "header.payload.signature"

    auth = CloudRunIamAuth(
        ["https://core-123456789.asia-southeast1.run.app"],
        enabled=True,
        token_fetcher=token_fetcher,
    )
    with httpx.Client(transport=httpx.MockTransport(handler), auth=auth) as client:
        client.get(
            "https://core-123456789.asia-southeast1.run.app/health/ready",
            headers={"Authorization": "Bearer application-service-jwt"},
        )
        client.get("https://external.example.test/path")

    assert requests[0].headers["Authorization"] == "Bearer application-service-jwt"
    assert requests[0].headers["X-Serverless-Authorization"] == "Bearer header.payload.signature"
    assert "X-Serverless-Authorization" not in requests[1].headers
    assert fetched == ["https://core-123456789.asia-southeast1.run.app"]


@pytest.mark.anyio
async def test_async_cloud_run_auth_caches_tokens_per_audience():
    requests = []
    fetched = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200)

    def token_fetcher(audience):
        fetched.append(audience)
        return f"header.{len(fetched)}.signature"

    auth = CloudRunIamAuth(
        ["https://document-123456789.asia-southeast1.run.app"],
        enabled=True,
        token_fetcher=token_fetcher,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=auth) as client:
        await client.get("https://document-123456789.asia-southeast1.run.app/health/ready")
        await client.get("https://document-123456789.asia-southeast1.run.app/api/v1/documents")

    assert len(fetched) == 1
    assert (
        requests[0].headers["X-Serverless-Authorization"]
        == requests[1].headers["X-Serverless-Authorization"]
    )


@pytest.mark.anyio
async def test_async_token_fetch_does_not_block_event_loop():
    import asyncio
    import threading

    loop_thread = threading.get_ident()
    token_threads = []
    auth = CloudRunIamAuth(
        ["https://core.example.test"],
        enabled=True,
        token_fetcher=lambda _: token_threads.append(threading.get_ident()) or "a.b.c",
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200)), auth=auth
    ) as client:
        await asyncio.wait_for(client.get("https://core.example.test/health"), timeout=2)
    assert token_threads and token_threads[0] != loop_thread


def test_disabled_cloud_run_auth_never_fetches_metadata_token():
    fetched = []
    auth = CloudRunIamAuth(
        ["https://core-123456789.asia-southeast1.run.app"],
        token_fetcher=lambda audience: fetched.append(audience) or "header.payload.signature",
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200)), auth=auth
    ) as client:
        response = client.get(
            "https://core-123456789.asia-southeast1.run.app/health/ready",
            headers={
                "Authorization": "Bearer user-jwt",
                "X-Serverless-Authorization": "Bearer caller-value",
            },
        )

    assert response.status_code == 200
    assert not fetched
