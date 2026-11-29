from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException


class ErrorDetail(BaseModel):
    code: str
    message: str
    correlation_id: UUID


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


def _error(request: Request, status: int, headers: dict[str, str] | None = None):
    correlation_id = getattr(request.state, "correlation_id", None)
    if not isinstance(correlation_id, UUID):
        correlation_id = uuid4()
    codes = {
        400: "BAD_REQUEST",
        401: "UNAUTHENTICATED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
        422: "VALIDATION_ERROR",
        503: "SERVICE_UNAVAILABLE",
    }
    messages = {
        401: "Thông tin xác thực không hợp lệ hoặc đã hết hạn.",
        403: "Bạn không được phép thực hiện thao tác này.",
        404: "Không tìm thấy nội dung yêu cầu.",
        409: "Yêu cầu không còn phù hợp với trạng thái hiện tại.",
        422: "Thông tin gửi lên chưa hợp lệ. Vui lòng kiểm tra lại.",
        503: "Dịch vụ đang tạm thời gián đoạn. Vui lòng thử lại sau.",
    }
    forwarded = {
        key: value
        for key, value in (headers or {}).items()
        if key.lower() in {"www-authenticate", "allow", "retry-after"}
    }
    forwarded.update(
        {
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
    )
    body = ErrorEnvelope(
        error=ErrorDetail(
            code=codes.get(status, "HTTP_ERROR" if status < 500 else "INTERNAL_ERROR"),
            message=messages.get(status, "Yêu cầu chưa được xử lý."),
            correlation_id=correlation_id,
        )
    )
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"), headers=forwarded)


def register_error_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        raw = request.headers.get("X-Correlation-ID") or request.headers.get("X-Request-ID")
        try:
            request.state.correlation_id = UUID(raw) if raw else uuid4()
        except ValueError:
            request.state.correlation_id = uuid4()
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = str(request.state.correlation_id)
        response.headers["X-Request-ID"] = str(request.state.correlation_id)
        return response

    @app.exception_handler(HTTPException)
    async def http_exception(request: Request, exc: HTTPException):
        return _error(request, exc.status_code, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception(request: Request, _exc: RequestValidationError):
        return _error(request, 422)

    @app.exception_handler(SQLAlchemyError)
    async def database_exception(request: Request, _exc: SQLAlchemyError):
        return _error(request, 503)

    @app.exception_handler(Exception)
    async def unexpected_exception(request: Request, _exc: Exception):
        return _error(request, 500)
