from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from lumi_service_auth import cloud_run_iam_auth
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from document_service.config import settings
from document_service.db import Database, DatabaseConfigurationError, database, get_db
from document_service.errors import register_error_handlers
from document_service.internal_api import router as internal_document_router
from document_service.public_api import router as public_document_router
from document_service.request_limits import UploadRequestSizeLimitMiddleware
from document_service.runtime import create_upload_scanner
from document_service.storage.interface import StorageBackend
from document_service.upload_security import MalwareScanner, MalwareScannerUnavailable


class LivenessResponse(BaseModel):
    status: Literal["live"] = "live"


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    db: Literal["connected"] = "connected"


def create_app(
    database_instance: Database = database,
    *,
    storage_backend: StorageBackend | None = None,
    upload_scanner: MalwareScanner | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        core_http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3, read=10, write=10, pool=3),
            follow_redirects=False,
            trust_env=False,
            auth=cloud_run_iam_auth(
                settings.cloud_run_iam_auth_enabled,
                [settings.core_api_url, settings.ai_api_url, settings.document_internal_url],
            ),
        )
        app.state.core_http_client = core_http_client
        app.state.storage_backend = storage_backend
        app.state.upload_scanner = (
            upload_scanner if upload_scanner is not None else create_upload_scanner()
        )
        try:
            yield
        finally:
            await core_http_client.aclose()
            database_instance.dispose()

    app = FastAPI(
        title="Lumi Document",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    register_error_handlers(app)
    app.add_middleware(
        UploadRequestSizeLimitMiddleware,
        maximum_file_bytes=settings.max_upload_size_bytes,
        multipart_overhead_bytes=settings.max_upload_request_overhead_bytes,
    )

    def app_database_session():
        try:
            factory = database_instance.session_factory()
        except DatabaseConfigurationError:
            raise HTTPException(status_code=503, detail="DATABASE_UNAVAILABLE") from None
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = app_database_session
    app.include_router(public_document_router)
    app.include_router(internal_document_router)

    @app.get("/health/live", response_model=LivenessResponse)
    def live() -> LivenessResponse:
        return LivenessResponse()

    @app.get("/health/ready", response_model=ReadinessResponse)
    async def ready(request: Request) -> ReadinessResponse:
        try:
            database_instance.ping()
        except (DatabaseConfigurationError, SQLAlchemyError) as exc:
            raise HTTPException(status_code=503, detail="Document database unavailable") from exc
        scanner = getattr(request.app.state, "upload_scanner", None)
        if scanner is None:
            raise HTTPException(status_code=503, detail="Document malware scanner unavailable")
        try:
            await scanner.check_ready()
        except MalwareScannerUnavailable as exc:
            raise HTTPException(status_code=503, detail="Document malware scanner unavailable") from exc
        return ReadinessResponse()

    return app


app = create_app()
