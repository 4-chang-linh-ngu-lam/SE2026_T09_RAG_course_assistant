from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

ASGIMessage = dict
ASGIReceive = Callable[[], Awaitable[ASGIMessage]]
ASGISend = Callable[[ASGIMessage], Awaitable[None]]


class UploadRequestSizeLimitMiddleware:
    def __init__(self, app, *, maximum_file_bytes: int, multipart_overhead_bytes: int):
        self.app = app
        self._maximum_request_bytes = maximum_file_bytes + multipart_overhead_bytes

    async def __call__(self, scope, receive: ASGIReceive, send: ASGISend):
        if not self._is_upload(scope):
            await self.app(scope, receive, send)
            return

        bytes_received = 0
        too_large = False

        async def limited_receive():
            nonlocal bytes_received, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                bytes_received += len(message.get("body", b""))
                if bytes_received > self._maximum_request_bytes:
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        async def limited_send(message):
            if not too_large:
                await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except Exception:
            if not too_large:
                raise
        if too_large:
            correlation_id = _correlation_id(scope)
            response = JSONResponse(
                {
                    "error": {
                        "code": "HTTP_ERROR",
                        "message": "Tệp gửi lên vượt quá giới hạn được phép.",
                        "correlation_id": str(correlation_id),
                        "details": {},
                    }
                },
                status_code=413,
                headers={
                    "X-Correlation-ID": str(correlation_id),
                    "X-Request-ID": str(correlation_id),
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
            await response(scope, receive, send)

    @staticmethod
    def _is_upload(scope) -> bool:
        if scope.get("type") != "http" or scope.get("method") != "POST":
            return False
        path = scope.get("path", "")
        return path == "/api/v1/documents" or (
            path.startswith("/api/v1/documents/") and path.endswith("/versions")
        )


def _correlation_id(scope) -> UUID:
    headers = Headers(scope=scope)
    canonical = headers.get("X-Correlation-ID")
    if canonical is not None:
        try:
            return UUID(canonical)
        except ValueError:
            return uuid4()
    alias = headers.get("X-Request-ID")
    if alias is not None:
        try:
            return UUID(alias)
        except ValueError:
            return uuid4()
    return uuid4()
