from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from lumi_service_auth import cloud_run_iam_auth
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from learning_service.api import internal_router as learning_internal_router
from learning_service.api import router as learning_router
from learning_service.config import settings
from learning_service.core_clients import CoreAuthorizationClient, CoreIdentityClient
from learning_service.db import database, get_db
from learning_service.document_source_client import LearningDocumentSourceClient
from learning_service.errors import register_error_handlers
from learning_service.notification_internal import router as notification_internal_router


class Liveness(BaseModel):
    status: Literal["live"] = "live"


class Readiness(BaseModel):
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
                [
                    settings.core_api_url,
                    settings.document_api_url,
                    settings.notification_api_url,
                    settings.ai_api_url,
                ],
            ),
        )
        app.state.core_http_client = client
        app.state.configuration = settings
        app.state.document_source_client = LearningDocumentSourceClient(settings, client=client)
        app.state.core_identity_client = CoreIdentityClient(client=client)
        app.state.core_authorization_client = CoreAuthorizationClient(client=client)
        try:
            yield
        finally:
            await client.aclose()
            database.dispose()

    app = FastAPI(
        title="Lumi Learning",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.include_router(learning_router)
    app.include_router(learning_internal_router)
    app.include_router(notification_internal_router)
    register_error_handlers(app)

    def app_database_session():
        try:
            factory = database.session_factory()
        except RuntimeError:
            raise HTTPException(status_code=503, detail="DATABASE_UNAVAILABLE") from None
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = app_database_session

    @app.get("/health/live", response_model=Liveness)
    def live() -> Liveness:
        return Liveness()

    @app.get("/health/ready", response_model=Readiness)
    def ready() -> Readiness:
        try:
            with database.engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
        except (RuntimeError, SQLAlchemyError) as exc:
            raise HTTPException(status_code=503, detail="Learning database unavailable") from exc
        return Readiness()

    return app


app = create_app()
