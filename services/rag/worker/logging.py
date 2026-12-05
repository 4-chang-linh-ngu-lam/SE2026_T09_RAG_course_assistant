"""Small JSON formatter that never serializes document contents."""

from __future__ import annotations

import json
import logging


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in (
            "document_id",
            "version_id",
            "job_id",
            "attempt_id",
            "worker_id",
            "tenant_id",
            "event",
            "duration_seconds",
            "trace_id",
            "span_id",
            "parent_span_id",
            "stage",
            "outcome",
            "count",
            "orphans",
            "missing_artifacts",
            "error_code",
            "error_message",
        ):
            if hasattr(record, key) and getattr(record, key) is not None:
                value = getattr(record, key)
                payload[key] = (
                    value if isinstance(value, (int, float, bool)) else str(value)
                )
        return json.dumps(payload, ensure_ascii=False)


def configure_worker_logging(level=logging.INFO) -> None:
    logger = logging.getLogger("services.rag.worker")
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.propagate = False
