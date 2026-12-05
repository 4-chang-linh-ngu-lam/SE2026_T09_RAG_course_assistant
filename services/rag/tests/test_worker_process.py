from __future__ import annotations

import time

import pytest

from services.rag.worker.isolation import StageExecutionError, run_isolated


def _return(value):
    return value


def _sleep(seconds):
    time.sleep(seconds)
    return "finished"


def _fail():
    raise ValueError("simulated stage failure")


def test_isolated_stage_returns_result():
    assert run_isolated(
        _return,
        {"ok": True},
        timeout_seconds=10,
        stage="test",
        error_code="TEST_FAILED",
    ) == {"ok": True}


def test_isolated_stage_terminates_timeout():
    started = time.perf_counter()
    with pytest.raises(TimeoutError, match="exceeded"):
        run_isolated(
            _sleep,
            30,
            timeout_seconds=0.1,
            stage="test",
            error_code="TIMEOUT",
        )
    assert time.perf_counter() - started < 10


def test_isolated_stage_preserves_error_taxonomy():
    with pytest.raises(StageExecutionError) as error:
        run_isolated(
            _fail,
            timeout_seconds=10,
            stage="test",
            error_code="OCR_UNAVAILABLE",
        )
    assert error.value.error_code == "OCR_UNAVAILABLE"
    assert "simulated stage failure" in str(error.value)
