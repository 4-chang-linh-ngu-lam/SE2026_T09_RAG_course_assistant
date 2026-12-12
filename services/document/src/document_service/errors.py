"""Safe Document error envelope and request correlation adapter."""

import re
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from document_service.contracts.dto import DocumentErrorDetail, DocumentErrorEnvelope
from document_service.db import DatabaseConfigurationError

_ERROR_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    405: "HTTP_ERROR",
    413: "HTTP_ERROR",
    415: "HTTP_ERROR",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    503: "SERVICE_UNAVAILABLE",
}
_STATUS_MESSAGES = {
    400: "Thông tin gửi lên chưa hợp lệ. Vui lòng kiểm tra lại.",
    401: "Thông tin xác thực không hợp lệ hoặc đã hết hạn.",
    403: "Dịch vụ gọi chưa được phép thực hiện thao tác này.",
    404: "Không tìm thấy nội dung yêu cầu.",
    409: "Yêu cầu không còn phù hợp với trạng thái hiện tại.",
    405: "Phương thức gửi yêu cầu này chưa được hỗ trợ.",
    413: "Tệp gửi lên vượt quá giới hạn được phép.",
    415: "Định dạng tệp gửi lên chưa được hỗ trợ.",
    422: "Thông tin gửi lên chưa hợp lệ. Vui lòng kiểm tra lại.",
    429: "Yêu cầu được gửi quá thường xuyên. Vui lòng thử lại sau.",
    500: "Hệ thống đang gặp sự cố. Vui lòng thử lại sau.",
    503: "Dịch vụ đang tạm thời gián đoạn. Vui lòng thử lại sau.",
}


def _correlation_id(request: Request) -> UUID:
    value = getattr(request.state, "correlation_id", None)
    return value if isinstance(value, UUID) else uuid4()


def _protocol_headers(exception_headers: dict[str, str] | None) -> dict[str, str]:
    if not exception_headers:
        return {}
    allowed = {
        "www-authenticate": "WWW-Authenticate",
        "allow": "Allow",
        "retry-after": "Retry-After",
    }
    forwarded: dict[str, str] = {}
    for name, value in exception_headers.items():
        canonical = allowed.get(name.lower())
        if not canonical or not value:
            continue
        if name.lower() == "retry-after" and not re.fullmatch(r"[0-9]+", value.strip()):
            continue
        forwarded[canonical] = value
    return forwarded


def _error_code(status_code: int) -> str:
    if status_code in _ERROR_CODES:
        return _ERROR_CODES[status_code]
    if 400 <= status_code < 500:
        return "HTTP_ERROR"
    return "INTERNAL_ERROR"


def _error_message(status_code: int) -> str:
    if status_code in _STATUS_MESSAGES:
        return _STATUS_MESSAGES[status_code]
    if 400 <= status_code < 500:
        return "Yêu cầu chưa được hỗ trợ."
    return _STATUS_MESSAGES[500]


def _error_response(
    request: Request,
    status_code: int,
    exception_headers: dict[str, str] | None = None,
) -> JSONResponse:
    correlation_id = _correlation_id(request)
    body = DocumentErrorEnvelope(
        error=DocumentErrorDetail(
            code=_error_code(status_code),
            message=_error_message(status_code),
            correlation_id=correlation_id,
        )
    )
    headers = _protocol_headers(exception_headers)
    # Canonical application headers always override the exception's arbitrary metadata.
    headers.update(
        {
            "X-Correlation-ID": str(correlation_id),
            "X-Request-ID": str(correlation_id),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Type": "application/json",
        }
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
        headers=headers,
        media_type="application/json",
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        # Core's X-Correlation-ID is canonical; X-Request-ID is the accepted alias.
        canonical = request.headers.get("X-Correlation-ID")
        if canonical is not None:
            try:
                correlation_id = UUID(canonical)
            except ValueError:
                correlation_id = uuid4()
        else:
            alias = request.headers.get("X-Request-ID")
            try:
                correlation_id = UUID(alias) if alias is not None else uuid4()
            except ValueError:
                correlation_id = uuid4()
        request.state.correlation_id = correlation_id

        response = await call_next(request)
        response.headers["X-Correlation-ID"] = str(correlation_id)
        response.headers["X-Request-ID"] = str(correlation_id)
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return _error_response(request, exc.status_code, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _exc: RequestValidationError):
        return _error_response(request, 422)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, _exc: SQLAlchemyError):
        return _error_response(request, 503)

    @app.exception_handler(DatabaseConfigurationError)
    async def database_configuration_error(request: Request, _exc: DatabaseConfigurationError):
        return _error_response(request, 503)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, _exc: Exception):
        return _error_response(request, 500)
