"""Long-running worker manager with retries, reaping and graceful shutdown."""

from __future__ import annotations

import logging
import threading
import time

from botocore.exceptions import BotoCoreError, ClientError
from qdrant_client.http.exceptions import ResponseHandlingException
from sqlalchemy.exc import DBAPIError

from ..ingestion.leases import LeaseHeartbeat, default_worker_id
from .isolation import StageExecutionError
from .worker_metrics import WorkerMetrics

RETRYABLE_ERRORS = {
    "STORAGE_UNAVAILABLE",
    "DB_UNAVAILABLE",
    "QDRANT_UNAVAILABLE",
    "OCR_UNAVAILABLE",
    "EMBEDDING_UNAVAILABLE",
    "TIMEOUT",
    "THROTTLED",
    "ATTEMPT_CONFLICT",
    "UNKNOWN",
}


def classify_error(error: Exception) -> str:
    if isinstance(error, StageExecutionError):
        return error.error_code
    if isinstance(error, TimeoutError):
        return "TIMEOUT"
    if isinstance(error, PermissionError):
        return "AUTHORIZATION_FAILED"
    if isinstance(error, ValueError):
        return "INVALID_INPUT"
    if isinstance(error, TypeError):
        return "RESULT_SERIALIZATION_FAILED"
    if isinstance(error, DBAPIError):
        return "DB_UNAVAILABLE"
    if isinstance(error, ResponseHandlingException):
        return "QDRANT_UNAVAILABLE"
    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in {"429", "500", "502", "503", "504", "Throttling", "SlowDown"}:
            return "STORAGE_UNAVAILABLE"
        return "STORAGE_FAILED"
    if isinstance(error, BotoCoreError):
        return "STORAGE_UNAVAILABLE"
    if type(error).__name__ in {"DocumentAttemptConflict", "IndexingAttemptConflict"}:
        return "ATTEMPT_CONFLICT"
    if type(error).__name__ == "StorageConflictError":
        return "STORAGE_CONFLICT"
    return "UNKNOWN"


class WorkerManager:
    def __init__(
        self,
        repository,
        runner,
        *,
        worker_id: str | None = None,
        poll_seconds: float = 0.25,
        lease_seconds: int = 60,
        metrics: WorkerMetrics | None = None,
        reconciler=None,
        vlm_retry_sweeper=None,
        shutdown_timeout: float = 30.0,
        reaper_seconds: float = 5.0,
        reconciler_seconds: float = 60.0,
        vlm_retry_seconds: float = 300.0,
        job_threads: int = 1,
    ):
        self.repository = repository
        self.runner = runner
        self.worker_id = worker_id or default_worker_id()
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self.metrics = metrics or WorkerMetrics()
        self.reconciler = reconciler
        self.vlm_retry_sweeper = vlm_retry_sweeper
        self.shutdown_timeout = shutdown_timeout
        self.reaper_seconds = reaper_seconds
        self.reconciler_seconds = reconciler_seconds
        self.vlm_retry_seconds = vlm_retry_seconds
        self.job_threads = job_threads
        if (
            poll_seconds <= 0
            or reaper_seconds <= 0
            or reconciler_seconds <= 0
            or vlm_retry_seconds <= 0
        ):
            raise ValueError("worker intervals must be positive")
        if job_threads < 1:
            raise ValueError("job_threads must be positive")
        self.stop_event = threading.Event()
        self.threads = []
        self.logger = logging.getLogger("services.rag.worker")

    def start(self) -> None:
        if self.threads:
            raise RuntimeError("worker manager already started")
        self.stop_event.clear()
        self.threads = [
            threading.Thread(
                target=self._run_jobs, daemon=True, name=f"worker-jobs-{index}"
            )
            for index in range(self.job_threads)
        ]
        self.threads.append(
            threading.Thread(target=self._run_reaper, daemon=True, name="worker-reaper")
        )
        if self.reconciler is not None:
            self.threads.append(
                threading.Thread(
                    target=self._run_reconciler, daemon=True, name="worker-reconciler"
                )
            )
        if self.vlm_retry_sweeper is not None:
            self.threads.append(
                threading.Thread(
                    target=self._run_vlm_retry, daemon=True, name="worker-vlm-retry"
                )
            )
        for thread in self.threads:
            thread.start()
        self.logger.info("worker_started", extra={"worker_id": self.worker_id})

    def _run_jobs(self) -> None:
        while not self.stop_event.is_set():
            try:
                job = self.repository.claim(
                    worker_id=self.worker_id, lease_seconds=self.lease_seconds
                )
                if job is None:
                    self.stop_event.wait(self.poll_seconds)
                    continue
                self._execute(job)
            except Exception as error:  # noqa: BLE001 - a failed cycle must not kill the worker
                self.metrics.record("worker_error")
                self.logger.warning(
                    "worker_cycle_failed",
                    extra={
                        "worker_id": self.worker_id,
                        "error_code": type(error).__name__,
                        "error_message": str(error)[:200],
                    },
                )
                self.stop_event.wait(self.poll_seconds)

    def _execute(self, job: dict) -> None:
        started = time.perf_counter()
        job_id, token = job["id"], job["attempt_token"]
        extra = {
            "job_id": job_id,
            "trace_id": getattr(job_id, "hex", str(job_id)),
            "document_id": job["document_id"],
            "version_id": job["version_id"],
            "tenant_id": job["tenant_id"],
            "worker_id": self.worker_id,
            "attempt_id": token,
        }
        try:
            with LeaseHeartbeat(
                lambda: self.repository.heartbeat(
                    job_id, token, lease_seconds=self.lease_seconds
                ),
                lease_seconds=self.lease_seconds,
            ):
                result = self.runner.run(job)
            extra["version_id"] = result.get("document_version_id") or job["version_id"]
            if result.get("status") == "NEEDS_REVIEW":
                self.repository.needs_review(job_id, token, result=result)
                self.metrics.record(
                    "needs_review", seconds=time.perf_counter() - started
                )
                self.logger.info("job_needs_review", extra=extra)
            else:
                self.repository.complete(job_id, token, result=result)
                self.metrics.record("succeeded", seconds=time.perf_counter() - started)
                self.logger.info("job_succeeded", extra=extra)
        except Exception as error:  # noqa: BLE001 - job failures become bounded job states
            code = classify_error(error)
            duration = time.perf_counter() - started
            self.logger.warning(
                "job_failed",
                extra={**extra, "error_code": code, "error_message": str(error)[:200]},
            )
            try:
                if code in RETRYABLE_ERRORS:
                    self.repository.retryable(
                        job_id,
                        token,
                        error_code=code,
                        delay_seconds=min(60, 2 ** job["attempts"]),
                    )
                    self.metrics.record("retry_scheduled", seconds=duration)
                else:
                    self.repository.terminal(job_id, token, error_code=code)
                    self.metrics.record("failed", seconds=duration)
            except Exception as state_error:  # noqa: BLE001 - reaper owns a lost lease now
                self.metrics.record("job_state_write_failed")
                self.logger.warning(
                    "job_state_write_failed",
                    extra={
                        **extra,
                        "error_code": type(state_error).__name__,
                        "error_message": str(state_error)[:200],
                    },
                )

    def _run_reaper(self) -> None:
        while not self.stop_event.is_set():
            try:
                reclaimed = self.repository.requeue_expired()
                if reclaimed:
                    self.metrics.record(
                        "lease_reclaimed", seconds=0, count=len(reclaimed)
                    )
                    self.logger.warning(
                        "expired_leases_reclaimed", extra={"count": len(reclaimed)}
                    )
            except Exception as error:  # noqa: BLE001 - retry maintenance on the next cycle
                self.metrics.record("reaper_error")
                self.logger.warning(
                    "reaper_failed",
                    extra={
                        "error_code": type(error).__name__,
                        "error_message": str(error)[:200],
                    },
                )
            self.stop_event.wait(self.reaper_seconds)

    def _run_reconciler(self) -> None:
        while not self.stop_event.is_set():
            try:
                report = self.reconciler.scan()
                self.metrics.set_gauge("orphans", len(report["orphans"]))
                self.metrics.set_gauge(
                    "missing_artifacts", len(report["missing_artifacts"])
                )
                self.metrics.set_gauge("last_reconcile_unixtime", time.time())
                if report["orphans"] or report["missing_artifacts"]:
                    self.logger.warning(
                        "artifact_reconciliation",
                        extra={
                            "orphans": len(report["orphans"]),
                            "missing_artifacts": len(report["missing_artifacts"]),
                        },
                    )
            except Exception as error:  # noqa: BLE001 - reconciliation is periodic and retryable
                self.metrics.record("reconciler_error")
                self.logger.warning(
                    "reconciliation_failed",
                    extra={
                        "error_code": type(error).__name__,
                        "error_message": str(error)[:200],
                    },
                )
            self.stop_event.wait(self.reconciler_seconds)

    def _run_vlm_retry(self) -> None:
        while not self.stop_event.is_set():
            try:
                report = self.vlm_retry_sweeper.sweep()
                self.metrics.set_gauge(
                    "vlm_retry_pending_blocks", int(report.get("pending_blocks", 0))
                )
                self.metrics.set_gauge("last_vlm_retry_unixtime", time.time())
                recovered = int(report.get("recovered_blocks", 0))
                if recovered > 0:
                    self.metrics.record("vlm_retry_recovered", seconds=0, count=recovered)
                    self.logger.info("vlm_retry_recovered", extra=report)
            except Exception as error:  # noqa: BLE001 - periodic retry must not kill worker
                self.metrics.record("vlm_retry_error")
                self.logger.warning(
                    "vlm_retry_failed",
                    extra={
                        "error_code": type(error).__name__,
                        "error_message": str(error)[:200],
                    },
                )
            self.stop_event.wait(self.vlm_retry_seconds)

    def stop(self) -> bool:
        self.stop_event.set()
        deadline = time.monotonic() + self.shutdown_timeout
        for thread in self.threads:
            thread.join(max(0, deadline - time.monotonic()))
        alive = any(thread.is_alive() for thread in self.threads)
        self.logger.info(
            "worker_stopped", extra={"worker_id": self.worker_id, "graceful": not alive}
        )
        self.threads = []
        return not alive
