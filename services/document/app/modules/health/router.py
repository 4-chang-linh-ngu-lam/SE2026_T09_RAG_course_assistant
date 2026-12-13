from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.common.auth import verify_internal_service_key
from app.common.db import DOCUMENT_SCHEMA, Db
from app.common.errors import AppError
from app.common.outbox import OutboxEvent
from app.common.storage import Storage
from app.modules.versions.models import DocumentVersion

router = APIRouter(prefix="/health", tags=["Health"])
metrics_router = APIRouter(
    tags=["Observability"],
    dependencies=[Depends(verify_internal_service_key)],
)


@router.get("/live")
def live() -> dict[str, str]:
    return {"status": "live"}


@router.get("/ready")
def ready(session: Db, storage: Storage) -> dict[str, str]:
    try:
        session.execute(text("SELECT 1"))
        connection = session.connection()
        if connection.dialect.name == "postgresql":
            usable = session.scalar(
                text(
                    "SELECT has_schema_privilege(current_user, oid, 'USAGE') "
                    "FROM pg_namespace WHERE nspname = :schema"
                ),
                {"schema": DOCUMENT_SCHEMA},
            )
        else:
            schema_map = connection.get_execution_options().get("schema_translate_map", {})
            usable = inspect(connection).has_table("documents", schema_map.get(DOCUMENT_SCHEMA))
        if not usable or not storage.check_ready():
            raise AppError(503)
    except (SQLAlchemyError, OSError) as exc:
        raise AppError(503) from exc
    return {"status": "ready", "db": "connected", "storage": "ready"}


@metrics_router.get("/metrics.prom")
def prometheus_metrics(session: Db) -> PlainTextResponse:
    """Export zero-PII Document service metrics over internal authentication."""
    now = datetime.now(UTC)
    status_rows = session.execute(
        select(DocumentVersion.processing_status, func.count()).group_by(
            DocumentVersion.processing_status
        )
    ).all()
    counts = {str(status): int(count) for status, count in status_rows}

    pending_outbox = session.scalars(
        select(OutboxEvent.available_at).where(OutboxEvent.published_at.is_(None))
    ).all()
    pending_count = len(pending_outbox)
    oldest_pending = 0.0
    for avail in pending_outbox:
        if avail is not None:
            avail_utc = avail if avail.tzinfo is not None else avail.replace(tzinfo=UTC)
            oldest_pending = max(oldest_pending, (now - avail_utc).total_seconds())

    lines = [
        "# HELP document_versions_by_status Document versions grouped by processing status.",
        "# TYPE document_versions_by_status gauge",
    ]
    for status in ("PENDING", "PROCESSING", "SUCCESS", "NEEDS_REVIEW", "FAILED"):
        lines.append(f'document_versions_by_status{{status="{status}"}} {counts.get(status, 0)}')
    lines.extend(
        [
            "# HELP document_outbox_pending Unpublished document outbox event count.",
            "# TYPE document_outbox_pending gauge",
            f"document_outbox_pending {pending_count}",
            "# HELP document_outbox_oldest_pending_seconds Age in seconds of oldest unpublished outbox event.",
            "# TYPE document_outbox_oldest_pending_seconds gauge",
            f"document_outbox_oldest_pending_seconds {oldest_pending:.6f}",
        ]
    )
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
