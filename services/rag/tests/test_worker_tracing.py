from __future__ import annotations

import io
import json
import logging
import uuid

from services.rag.worker.logging import JsonLogFormatter
from services.rag.worker.spans import trace_span


def test_trace_span_emits_structured_ids_and_duration():
    logger = logging.getLogger("services.rag.worker")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    trace_id = uuid.uuid4()
    try:
        with trace_span(trace_id=trace_id, stage="unit_test"):
            pass
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
    event = json.loads(stream.getvalue())
    assert event["message"] == "stage_completed"
    assert event["trace_id"] == trace_id.hex
    assert event["span_id"]
    assert event["stage"] == "unit_test"
    assert event["outcome"] == "SUCCEEDED"
    assert event["duration_seconds"] >= 0
