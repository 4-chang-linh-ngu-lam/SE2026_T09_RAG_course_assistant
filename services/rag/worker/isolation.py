"""Terminable subprocess stages for CPU/document work that can outlive a lease."""

from __future__ import annotations

import multiprocessing
import queue as queue_module
import uuid


class StageExecutionError(RuntimeError):
    def __init__(self, stage: str, error_code: str, message: str):
        super().__init__(f"{stage}: {message[:200]}")
        self.error_code = error_code


def _invoke(function, args, kwargs, queue):
    try:
        queue.put({"status": "ok", "value": function(*args, **kwargs)})
    except Exception as error:  # noqa: BLE001 - transport a bounded worker failure
        queue.put(
            {
                "status": "error",
                "error_type": type(error).__name__,
                "message": str(error)[:200],
            }
        )


def run_isolated(
    function, *args, timeout_seconds: float, stage: str, error_code: str, **kwargs
):
    if timeout_seconds <= 0:
        raise ValueError("stage timeout must be positive")
    context = multiprocessing.get_context("spawn")
    queue = context.Queue(maxsize=1)
    process = context.Process(
        target=_invoke,
        args=(function, args, kwargs, queue),
        name=f"lumi-{stage}-{uuid.uuid4().hex}",
    )
    process.start()
    try:
        process.join(timeout_seconds)
        if process.is_alive():
            process.terminate()
            process.join(5)
            raise TimeoutError(f"{stage} exceeded {timeout_seconds} seconds")
        try:
            result = queue.get(timeout=1)
        except queue_module.Empty as error:
            raise StageExecutionError(
                stage, error_code, "stage exited without a result"
            ) from error
        if result["status"] == "error":
            raise StageExecutionError(
                stage,
                error_code,
                f"{result['error_type']}: {result['message']}",
            )
        return result["value"]
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
        queue.close()
        queue.join_thread()
