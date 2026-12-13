"""Dependency-free structured trace spans for indexing and ingestion stages."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import contextmanager


def _trace_id(value) -> str:
    try:
        return uuid.UUID(str(value)).hex
    except ValueError:
        return str(value)[:128]


@contextmanager
def trace_span(
    *, trace_id, stage: str, document_id=None, version_id=None, parent_span_id=None
):
    logger = logging.getLogger("services.rag.worker")
    span_id = uuid.uuid4().hex
    extra = {
        "trace_id": _trace_id(trace_id),
        "span_id": span_id,
        "parent_span_id": parent_span_id,
        "stage": stage,
        "document_id": document_id,
        "version_id": version_id,
    }
    started = time.perf_counter()
    try:
        yield span_id
    except Exception as error:
        logger.warning(
            "stage_failed",
            extra={
                **extra,
                "outcome": "FAILED",
                "duration_seconds": time.perf_counter() - started,
                "error_code": type(error).__name__,
                "error_message": str(error)[:200],
            },
        )
        raise
    else:
        logger.info(
            "stage_completed",
            extra={
                **extra,
                "outcome": "SUCCEEDED",
                "duration_seconds": time.perf_counter() - started,
            },
        )
