"""Dispatch bounded Cloud Run Jobs without making Cloud Tasks the job store.

The caller must persist its business operation before invoking this adapter and
must arrange a bounded reconciliation trigger for committed but unsent work.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

_RESOURCE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_PROJECT = re.compile(r"^[a-z][a-z0-9-]{4,61}[a-z0-9]$")


class TaskDispatchError(RuntimeError):
    """Enqueue was not confirmed and the durable business record remains pending."""


def dispatch_cycle_id(now: datetime | None = None) -> int:
    """Stable hourly wake-up identity so a consumed task can be re-created next cycle."""
    current = now or datetime.now(UTC)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("dispatch cycle time must be timezone-aware")
    # One million hourly IDs last over a century; the modulo is only a bounded
    # task-name input, while Cloud Tasks deduplicates recent names for 24 hours.
    return int(current.timestamp() // 3600) % 1_000_000 + 1


class CloudTasksClient(Protocol):
    def create_task(self, *, request: dict, timeout: float): ...


def create_cloud_tasks_client() -> CloudTasksClient:
    """Use ADC for the dispatcher's own identity; no service account key file."""
    try:
        from google.auth.exceptions import GoogleAuthError
        from google.cloud import tasks_v2
    except ImportError as exc:
        raise TaskDispatchError("Cloud Tasks dependencies are unavailable") from exc
    try:
        return tasks_v2.CloudTasksClient()
    except (GoogleAuthError, OSError, ValueError) as exc:
        raise TaskDispatchError("Cloud Tasks identity is unavailable") from exc


@dataclass(frozen=True)
class JobTarget:
    project: str
    region: str
    queue: str
    job: str
    invoker_service_account: str

    def __post_init__(self) -> None:
        if not _PROJECT.fullmatch(self.project):
            raise ValueError("invalid project ID")
        if not all(_RESOURCE.fullmatch(v) for v in (self.region, self.queue, self.job)):
            raise ValueError("invalid region, queue or job")
        suffix = f"@{self.project}.iam.gserviceaccount.com"
        if not self.invoker_service_account.endswith(suffix):
            raise ValueError("invoker must be a service account in the configured project")
        account = self.invoker_service_account.removesuffix(suffix)
        if not _RESOURCE.fullmatch(account):
            raise ValueError("invalid service account")


def enqueue_job(
    client: CloudTasksClient,
    target: JobTarget,
    *,
    operation_id: str,
    dispatch_attempt: int,
    timeout_seconds: float = 5,
    schedule_time: datetime | None = None,
) -> str:
    """Create a deterministic authenticated wake-up task for a durable operation.

    Reuse operation_id and dispatch_attempt after an ambiguous API response.
    A later reconciliation may use a new attempt only after checking database
    state; duplicate execution remains possible and must be fenced by the worker.
    """
    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 256:
        raise ValueError("invalid operation identity")
    if type(dispatch_attempt) is not int or not 0 <= dispatch_attempt <= 1_000_000:
        raise ValueError("invalid dispatch attempt")
    if schedule_time is not None and (
        not isinstance(schedule_time, datetime)
        or schedule_time.tzinfo is None
        or schedule_time.utcoffset() is None
    ):
        raise ValueError("schedule time must be timezone-aware")
    if (
        not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or not 0 < timeout_seconds <= 30
    ):
        raise ValueError("invalid dispatch timeout")
    parent = f"projects/{target.project}/locations/{target.region}/queues/{target.queue}"
    identity = "\0".join((target.job, operation_id, str(dispatch_attempt)))
    task_id = "lumi-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
    name = f"{parent}/tasks/{task_id}"
    job_url = (
        f"https://run.googleapis.com/v2/projects/{target.project}/locations/"
        f"{target.region}/jobs/{target.job}:run"
    )
    request = {
        "parent": parent,
        "task": {
            "name": name,
            "http_request": {
                "http_method": 1,  # google.cloud.tasks.v2.HttpMethod.POST
                "url": job_url,
                "headers": {"Content-Type": "application/json"},
                "body": b"{}",
                "oauth_token": {
                    "service_account_email": target.invoker_service_account,
                    "scope": "https://www.googleapis.com/auth/cloud-platform",
                },
            },
        },
    }
    if schedule_time is not None:
        request["task"]["schedule_time"] = schedule_time
    try:
        client.create_task(request=request, timeout=timeout_seconds)
    except Exception as exc:
        # An existing name can also represent a recently deleted task, so it is
        # never evidence that a pending business operation will be processed.
        raise TaskDispatchError("Cloud Task enqueue outcome requires reconciliation") from exc
    return name
