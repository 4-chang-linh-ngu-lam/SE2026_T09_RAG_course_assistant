"""Operational API for the durable RAG worker runtime."""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from services.document.metadata import DocumentPublicationError
from services.rag.ingestion.cli import DeterministicTestEncoder
from services.rag.worker.auth import require_scope
from services.rag.worker.bootstrap import Runtime
from services.rag.worker.job_repository import QueueBackpressureError
from services.rag.worker.logging import configure_worker_logging
from services.rag.worker.secret_loader import runtime_secret


class UploadRequest(BaseModel):
    source_key: str = Field(min_length=1, max_length=1024)
    tenant_id: str = Field(min_length=1, max_length=64)
    priority: int = Field(default=100, ge=0, le=1000)


class RetryRequest(BaseModel):
    indexing: bool = False


class ReviewRequest(BaseModel):
    decision: Literal["RETRY_IDP", "RETRY_INDEXING"]
    reviewed_by: str = Field(min_length=1, max_length=64)
    reason_code: str = Field(min_length=1, max_length=64)


class DeleteRequest(BaseModel):
    requested_by: str = Field(min_length=1, max_length=64)
    reason_code: str = Field(min_length=1, max_length=64)
    mode: str = "SOFT_DELETE"


def create_app(
    *, runtime: Runtime | None = None, encoder=None, idp_runner=None
) -> FastAPI:
    configure_worker_logging()
    app = FastAPI(title="Lumi RAG Worker API", version="0.1.0")
    state = runtime or Runtime(
        encoder=encoder or DeterministicTestEncoder(), idp_runner=idp_runner
    )
    app.state.runtime = state

    @app.on_event("startup")
    def start() -> None:
        state.start()

    @app.on_event("shutdown")
    def stop() -> None:
        state.stop()

    def call(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except QueueBackpressureError as error:
            raise HTTPException(
                status_code=429,
                detail="ingestion queue is at capacity",
                headers={"Retry-After": "5"},
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except DocumentPublicationError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error

    @app.get("/health/live")
    def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict:
        try:
            with state.document_engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            with state.ai_engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            state.input_storage.client.head_bucket(Bucket=state.input_storage.bucket)
            if state.qdrant is not None:
                state.qdrant.get_collections()
            return {"status": "ok", "workers": state.manager.threads != []}
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="dependencies unavailable"
            ) from error

    @app.get("/metrics", dependencies=[Depends(require_scope("READ"))])
    def metrics() -> dict:
        return state.manager.metrics.snapshot(state.jobs)

    @app.get("/metrics.prom", dependencies=[Depends(require_scope("READ"))])
    def prometheus() -> Response:
        snapshot = state.manager.metrics.snapshot(state.jobs)
        lines = []
        for status, count in snapshot["by_status"].items():
            lines.append(f'rag_jobs_by_status{{status="{status.lower()}"}} {count}')
        for event, count in snapshot["events"].items():
            lines.append(f'rag_worker_events_total{{event="{event}"}} {count}')
        lines.append(f"rag_oldest_queued_seconds {snapshot['oldest_queued_seconds']}")
        for stage, values in snapshot["durations"].items():
            for quantile, key in (("0.5", "p50"), ("0.95", "p95")):
                lines.append(
                    f'rag_worker_stage_duration_seconds{{stage="{stage}",quantile="{quantile}"}} {values[key]}'
                )
        for name, value in snapshot["gauges"].items():
            lines.append(f"rag_{name} {value}")
        for alert in snapshot["alerts"]:
            lines.append(
                f'rag_active_alerts{{code="{alert["code"]}",severity="{alert["severity"]}"}} 1'
            )
        return Response(
            content="\n".join(lines) + "\n",
            media_type="text/plain; version=0.0.4",
        )

    @app.get("/alerts", dependencies=[Depends(require_scope("READ"))])
    def alerts() -> dict:
        snapshot = state.manager.metrics.snapshot(state.jobs)
        return {"alerts": snapshot["alerts"]}

    @app.post(
        "/v1/jobs/uploads",
        dependencies=[Depends(require_scope("WRITE"))],
        status_code=202,
    )
    def upload(request: UploadRequest) -> dict:
        return call(
            state.enqueue_upload,
            source_key=request.source_key,
            tenant_id=request.tenant_id,
            priority=request.priority,
        )

    @app.get("/v1/jobs", dependencies=[Depends(require_scope("READ"))])
    def jobs(limit: int = 100) -> list[dict]:
        return call(state.jobs.list, limit=max(1, min(limit, 200)))

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_scope("READ"))])
    def job(job_id: str) -> dict:
        value = call(state.jobs.get, job_id)
        if value is None:
            raise HTTPException(status_code=404, detail="job not found")
        return value

    @app.post(
        "/v1/jobs/{job_id}/retry",
        dependencies=[Depends(require_scope("WRITE"))],
        status_code=202,
    )
    def retry(job_id: str, request: RetryRequest) -> dict:
        return call(state.retry, job_id, indexing=request.indexing)

    @app.post(
        "/v1/jobs/{job_id}/review",
        dependencies=[Depends(require_scope("ADMIN"))],
        status_code=202,
    )
    def review(job_id: str, request: ReviewRequest) -> dict:
        return call(
            state.review,
            job_id,
            decision=request.decision,
            reviewed_by=request.reviewed_by,
            reason_code=request.reason_code,
        )

    @app.get("/v1/audit", dependencies=[Depends(require_scope("ADMIN"))])
    def audit(document_id: str | None = None, limit: int = 100) -> list[dict]:
        return call(
            state.audit.list,
            document_id=document_id,
            limit=max(1, min(limit, 200)),
        )

    @app.get(
        "/v1/documents/{document_id}/lineage",
        dependencies=[Depends(require_scope("READ"))],
    )
    def lineage(document_id: str) -> dict:
        return call(state.lineage, document_id)

    @app.post(
        "/v1/documents/{document_id}/delete",
        dependencies=[Depends(require_scope("ADMIN"))],
        status_code=202,
    )
    def delete(document_id: str, request: DeleteRequest) -> dict:
        return call(
            state.delete,
            document_id,
            requested_by=request.requested_by,
            reason_code=request.reason_code,
            mode=request.mode,
        )

    @app.post(
        "/v1/documents/{document_id}/restore",
        dependencies=[Depends(require_scope("ADMIN"))],
    )
    def restore(document_id: str) -> dict:
        return call(state.restore, document_id)

    return app


app = (
    create_app()
    if runtime_secret("DOCUMENT_DATABASE_URL") and runtime_secret("RAG_DATABASE_URL")
    else None
)
