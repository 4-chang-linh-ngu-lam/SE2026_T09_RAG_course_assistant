import asyncio

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from document_service.errors import register_error_handlers
from document_service.request_limits import UploadRequestSizeLimitMiddleware


def _app(max_bytes: int) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        UploadRequestSizeLimitMiddleware,
        maximum_file_bytes=max_bytes,
        multipart_overhead_bytes=0,
    )

    @app.post("/api/v1/documents")
    async def consume_upload(request: Request):
        payload = bytearray()
        async for part in request.stream():
            payload.extend(part)
        return JSONResponse({"received": len(payload)})

    return app


def _post_stream(app, chunks):
    async def body():
        for chunk in chunks:
            yield chunk

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await client.post("/api/v1/documents", content=body())

    return asyncio.run(send())


def test_upload_body_limit_counts_chunks_without_relying_on_content_length():
    response = _post_stream(_app(4), [b"12", b"34"])
    assert response.status_code == 200
    assert response.json() == {"received": 4}


def test_upload_body_limit_rejects_oversized_chunked_request():
    response = _post_stream(_app(4), [b"12", b"345"])
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "HTTP_ERROR"
