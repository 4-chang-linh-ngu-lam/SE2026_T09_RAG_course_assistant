"""Operational API for the durable RAG worker runtime."""

from __future__ import annotations

import os
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from services.document.metadata import DocumentPublicationError
from services.rag.ingestion.cli import DeterministicTestEncoder
from services.rag.serving.cache_quota import QuotaExceededError
from services.rag.serving.live_loader import (
    build_live_query_service,
    resolve_runtime_encoder,
)
from services.rag.serving.resilience import CircuitOpenError, GeneratorOverloadedError
from services.rag.serving.service import OnlineRagService, QueryRequestPayload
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


class OnlineQueryRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    user_id: str = Field(min_length=1, max_length=64)
    class_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=8192)
    conversation_id: str | None = Field(default=None, max_length=128)
    scope_source_ids: list[str] = Field(default_factory=list, max_length=64)
    authorized_document_ids: list[str] | None = Field(default=None, max_length=256)


def _resolve_encoder(encoder):
    return resolve_runtime_encoder(encoder)


def create_app(
    *,
    runtime: Runtime | None = None,
    encoder=None,
    idp_runner=None,
    query_service=None,
) -> FastAPI:
    configure_worker_logging()
    app = FastAPI(title="Lumi RAG Worker API", version="0.1.0")
    state = runtime or Runtime(
        encoder=_resolve_encoder(encoder), idp_runner=idp_runner
    )
    app.state.runtime = state
    app.state.query_service = (
        query_service
        if query_service is not None
        else (build_live_query_service(state) if runtime is None else None)
    )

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
            svc = app.state.query_service
            if svc is not None and callable(getattr(getattr(svc, "state_store", None), "ping", None)):
                if not svc.state_store.ping():
                    raise RuntimeError("state store ping failed")
            return {
                "status": "ok",
                "workers": state.manager.threads != [],
                "role": "combined" if getattr(state, "enable_workers", True) else "api",
                "serving_ready": svc is not None,
            }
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
        svc = app.state.query_service
        if svc is not None:
            try:
                serving = svc.health()
                counts = serving.get("counts") or {}
                lines.append(
                    f"rag_query_requests_total {int(counts.get('total_requests', 0))}"
                )
                for outcome in (
                    "answered",
                    "misconception_corrected",
                    "needs_clarification",
                    "insufficient_evidence",
                    "generation_failed",
                    "overloaded_429",
                    "quota_exceeded_429",
                    "circuit_open_503",
                    "auth_denied_403",
                ):
                    lines.append(
                        f'rag_query_outcomes_total{{outcome="{outcome}"}} {int(counts.get(outcome, 0))}'
                    )
                lines.append(
                    f"rag_query_cache_hits_total {int(counts.get('cache_hits', 0))}"
                )
                lines.append(
                    f"rag_query_cache_misses_total {int(counts.get('cache_misses', 0))}"
                )
                lat = serving.get("latency_ms") or {}
                lines.append(
                    f'rag_query_latency_seconds{{quantile="0.5"}} {round(float(lat.get("p50", 0.0)) / 1000.0, 4)}'
                )
                lines.append(
                    f'rag_query_latency_seconds{{quantile="0.95"}} {round(float(lat.get("p95", 0.0)) / 1000.0, 4)}'
                )
                if "published_documents" in serving:
                    lines.append(
                        f"rag_published_documents {int(serving['published_documents'])}"
                    )
                backend = serving.get("dense_backend")
                if backend:
                    lines.append(
                        f'rag_serving_dense_backend_info{{backend="{backend}"}} 1'
                    )
                gen = serving.get("generator") or {}
                if "in_flight" in gen:
                    lines.append(f"rag_llm_in_flight {int(gen['in_flight'])}")
                if "total_calls" in gen:
                    lines.append(f"rag_llm_calls_total {int(gen['total_calls'])}")
                if "overloaded_rejects" in gen:
                    lines.append(
                        f"rag_llm_overloaded_rejects_total {int(gen['overloaded_rejects'])}"
                    )
                if "vision_degradations" in gen:
                    lines.append(
                        f"rag_llm_vision_degradations_total {int(gen['vision_degradations'])}"
                    )
                cb = gen.get("circuit_breaker") or {}
                if "state" in cb:
                    lines.append(
                        f"rag_circuit_breaker_open {1 if cb['state'] == 'open' else 0}"
                    )
                    lines.append(
                        f"rag_circuit_breaker_trips_total {int(cb.get('total_trips', 0))}"
                    )
            except Exception:
                lines.append("rag_serving_metrics_scrape_error 1")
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
    def jobs(limit: int = 100, status: str | None = None) -> list[dict]:
        return call(
            state.jobs.list,
            limit=max(1, min(limit, 200)),
            **({"status": status} if status is not None else {}),
        )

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

    def _require_query_service() -> OnlineRagService:
        svc = app.state.query_service
        if svc is None:
            raise HTTPException(
                status_code=503, detail="online query serving is not configured"
            )
        return svc

    @app.get("/v1/serving/health", dependencies=[Depends(require_scope("READ"))])
    def serving_health() -> dict:
        return _require_query_service().health()

    @app.post("/v1/query", dependencies=[Depends(require_scope("READ"))])
    def online_query(request: OnlineQueryRequest) -> dict:
        svc = _require_query_service()
        payload = QueryRequestPayload(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            class_id=request.class_id,
            query=request.query,
            conversation_id=request.conversation_id,
            scope_source_ids=tuple(request.scope_source_ids),
            authorized_document_ids=(
                tuple(request.authorized_document_ids)
                if request.authorized_document_ids is not None
                else None
            ),
        )
        try:
            return svc.query(payload)
        except QuotaExceededError as error:
            raise HTTPException(
                status_code=429,
                detail=str(error),
                headers={"Retry-After": str(error.retry_after_seconds)},
            ) from error
        except GeneratorOverloadedError as error:
            raise HTTPException(
                status_code=429,
                detail=str(error),
                headers={"Retry-After": "3"},
            ) from error
        except CircuitOpenError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/v1/query/stream", dependencies=[Depends(require_scope("READ"))])
    def online_query_stream(request: OnlineQueryRequest) -> StreamingResponse:
        svc = _require_query_service()
        payload = QueryRequestPayload(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            class_id=request.class_id,
            query=request.query,
            conversation_id=request.conversation_id,
            scope_source_ids=tuple(request.scope_source_ids),
            authorized_document_ids=(
                tuple(request.authorized_document_ids)
                if request.authorized_document_ids is not None
                else None
            ),
        )
        return StreamingResponse(
            svc.stream_query(payload),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.delete(
        "/v1/conversations/{conversation_id}",
        dependencies=[Depends(require_scope("WRITE"))],
    )
    def delete_conversation(
        conversation_id: str, tenant_id: str, user_id: str
    ) -> dict:
        svc = _require_query_service()
        try:
            svc.delete_conversation(tenant_id, user_id, conversation_id)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {"status": "deleted", "conversation_id": conversation_id}

    return app


app = (
    create_app()
    if runtime_secret("DOCUMENT_DATABASE_URL") and runtime_secret("RAG_DATABASE_URL")
    else None
)
