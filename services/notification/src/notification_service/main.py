from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from lumi_service_auth import cloud_run_iam_auth
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from notification_service.api import router as public_router
from notification_service.config import settings
from notification_service.core_clients import CoreIdentityClient
from notification_service.db import database, get_db
from notification_service.errors import register_error_handlers
from notification_service.internal_api import router as internal_router


class LiveResponse(BaseModel):
    status: Literal["live"] = "live"


class ReadyResponse(BaseModel):
    status: Literal["ready"] = "ready"
    database: Literal["connected"] = "connected"


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3, read=10, write=10, pool=3),
            follow_redirects=False,
            trust_env=False,
            auth=cloud_run_iam_auth(
                settings.cloud_run_iam_auth_enabled,
                [settings.core_api_url, settings.learning_api_url],
            ),
        )
        app.state.core_identity_client = CoreIdentityClient(client=client)
        try:
            yield
        finally:
            await client.aclose()
            database.dispose()

    app = FastAPI(
        title="Lumi Notification",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.include_router(public_router)
    app.include_router(internal_router)
    register_error_handlers(app)

    @app.middleware("http")
    async def private_response_headers(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/v1/notifications") or request.url.path.startswith(
            "/api/v1/notification-preferences"
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    def app_database_session():
        try:
            factory = database.session_factory()
        except RuntimeError:
            raise HTTPException(503, "DATABASE_UNAVAILABLE") from None
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = app_database_session

    @app.get("/health/live", response_model=LiveResponse)
    def live():
        return LiveResponse()

    @app.get("/health/ready", response_model=ReadyResponse)
    def ready():
        try:
            with database.engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
        except (RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "DATABASE_UNAVAILABLE") from None
        return ReadyResponse()

    return app


app = create_app()
