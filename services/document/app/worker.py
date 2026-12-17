"""Process Document versions and relay transactional outbox events."""

import argparse
import ctypes
import gc
import json
import logging
import os
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from math import isfinite
from threading import Event, Thread
from time import sleep
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.model_registry  # noqa: F401
from app.common.config import Settings, get_settings
from app.common.db import SessionLocal, transaction, utc_now
from app.common.outbox import OutboxEvent
from app.common.storage import StorageBackend, get_storage
from app.modules.versions.public import (
    list_success_version_ids,
    probe_idp_runtime,
    process_next_version,
)

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], Session]
Publisher = Callable[[OutboxEvent], None]


def log_outbox_event(event: OutboxEvent) -> None:
    metadata = {
        "event_id": str(event.id),
        "event_type": event.event_type,
        "aggregate_id": str(event.aggregate_id),
        "aggregate_version": event.aggregate_version,
    }
    logger.info("Document outbox event %s", json.dumps(metadata))


class OutboxConsumerUnconfigured(RuntimeError):
    """The event has a consumer (the AI service) that this worker cannot reach."""

    error_code = "OUTBOX_CONSUMER_UNCONFIGURED"


def is_ai_event(event: OutboxEvent) -> bool:
    """Events the publisher below forwards to the AI service."""
    payload = event.payload_json or {}
    return (
        event.event_type in ("document.version.published", "document.deleted")
        or (event.event_type == "document.grant.changed" and payload.get("is_active") is False)
    )


def hold_ai_events(event: OutboxEvent) -> None:
    """Publisher used while AI is not configured.

    Events AI consumes stay pending (retried with the usual backoff) instead of being
    marked published, so a worker started later with AI configured delivers them and
    no published version goes unindexed. Other events are only logged.
    """
    log_outbox_event(event)
    if is_ai_event(event):
        raise OutboxConsumerUnconfigured


def build_outbox_publisher(
    config: Settings,
    session_factory: SessionFactory,
    *,
    http_client: httpx.Client | None = None,
) -> Publisher:
    base = config.ai_api_url.rstrip("/") if config.ai_api_url else None
    secret = (
        config.ai_internal_service_secret.get_secret_value()
        if config.ai_internal_service_secret is not None
        else None
    )
    if not base or not secret:
        return hold_ai_events

    client = http_client or httpx.Client(
        timeout=config.ai_client_timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    )

    def _post(path: str, body: dict | None, correlation_id: str) -> None:
        headers = {"X-Service-Key": secret, "X-Correlation-ID": correlation_id}
        response = client.post(f"{base}{path}", headers=headers, json=body)
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"AI service returned {response.status_code}")

    def publish(event: OutboxEvent) -> None:
        log_outbox_event(event)
        payload = event.payload_json or {}
        correlation_id = str(event.id)
        if event.event_type == "document.version.published":
            version_id = payload.get("version_id")
            document_id = payload.get("document_id") or str(event.aggregate_id)
            if version_id:
                _post(
                    f"/internal/v1/document-versions/{version_id}/index/build",
                    {
                        "document_id": str(document_id),
                        "canonical_sha256": payload.get("canonical_sha256"),
                    },
                    correlation_id,
                )
        elif event.event_type == "document.deleted":
            document_id_raw = payload.get("document_id")
            if document_id_raw:
                document_id = UUID(str(document_id_raw))
                with session_factory() as session:
                    version_ids = list_success_version_ids(session, document_id)
                for vid in version_ids:
                    _post(
                        f"/internal/v1/document-versions/{vid}/index/delete",
                        None,
                        correlation_id,
                    )
        elif event.event_type == "document.grant.changed" and payload.get("is_active") is False:
            document_id_raw = payload.get("document_id")
            if document_id_raw:
                document_id = UUID(str(document_id_raw))
                with session_factory() as session:
                    version_ids = list_success_version_ids(session, document_id)
                for vid in version_ids:
                    _post(
                        f"/internal/v1/document-versions/{vid}/grant-invalidation",
                        None,
                        correlation_id,
                    )

    return publish


def relay_outbox_events(
    session_factory: SessionFactory, *, publisher: Publisher = log_outbox_event
) -> int:
    eligible_at = utc_now()
    query = (
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None), OutboxEvent.available_at <= eligible_at)
        .order_by(OutboxEvent.available_at, OutboxEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    relayed = 0
    while True:
        with session_factory() as session, transaction(session):
            event = session.scalar(query)
            if event is None:
                return relayed
            try:
                publisher(event)
            except Exception as exc:  # noqa: BLE001 - Publishers may raise transport-specific exceptions.
                event.attempts += 1
                event.last_error_code = getattr(exc, "error_code", "OUTBOX_PUBLISH_FAILED")
                delay = min(300, 2 ** min(event.attempts, 9))
                event.available_at = utc_now() + timedelta(seconds=delay)
            else:
                event.published_at = utc_now()
                event.last_error_code = None
                relayed += 1


def _trim_process_memory() -> bool:
    """Run Python GC and best-effort glibc malloc_trim(0) on Linux."""
    gc.collect()
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL("libc.so.6")
        return bool(libc.malloc_trim(0))
    except (OSError, AttributeError):
        return False


def run_once(
    session_factory: SessionFactory,
    storage: StorageBackend,
    config: Settings,
    *,
    publisher: Publisher = log_outbox_event,
) -> None:
    concurrency = max(1, int(getattr(config, "document_worker_concurrency", 1) or 1))
    if concurrency <= 1:
        while process_next_version(session_factory, storage, config):
            relay_outbox_events(session_factory, publisher=publisher)
            _trim_process_memory()
        relay_outbox_events(session_factory, publisher=publisher)
        return

    def _worker_loop() -> None:
        while process_next_version(session_factory, storage, config):
            relay_outbox_events(session_factory, publisher=publisher)
            _trim_process_memory()

    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="doc-ver") as pool:
        futures = [pool.submit(_worker_loop) for _ in range(concurrency)]
        for fut in futures:
            fut.result()
    relay_outbox_events(session_factory, publisher=publisher)


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process available work and exit.")
    parser.add_argument("--poll-seconds", type=float, help="Time between worker passes.")
    args = parser.parse_args(argv)
    config = get_settings()
    poll_seconds = config.document_worker_poll_seconds
    if args.poll_seconds is not None:
        if not isfinite(args.poll_seconds) or args.poll_seconds <= 0:
            parser.error("--poll-seconds must be a finite positive number")
        poll_seconds = args.poll_seconds
    storage = get_storage()
    logging.basicConfig(level=logging.INFO)
    runtime_report = probe_idp_runtime(config)
    if runtime_report is not None:
        runtime_logger = logging.getLogger("app.runtime_compatibility")
        if runtime_report.get("errors") or runtime_report.get("warnings"):
            runtime_logger.warning(
                "IDP runtime compatibility probe status=%s errors=%s warnings=%s",
                runtime_report.get("status"),
                runtime_report.get("errors"),
                runtime_report.get("warnings"),
            )
        else:
            runtime_logger.info(
                "IDP runtime compatibility probe status=%s", runtime_report.get("status")
            )
    http_client: httpx.Client | None = None
    publisher: Publisher = hold_ai_events
    if not (config.ai_api_url and config.ai_internal_service_secret is not None):
        logger.warning(
            "AI service is not configured: AI outbox events stay pending until it is"
        )
    else:
        http_client = httpx.Client(
            timeout=config.ai_client_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        )
        publisher = build_outbox_publisher(config, SessionLocal, http_client=http_client)
    stop_outbox = Event()
    outbox_thread: Thread | None = None
    if not args.once:

        def _outbox_relay_loop() -> None:
            while not stop_outbox.wait(poll_seconds):
                try:
                    relay_outbox_events(SessionLocal, publisher=publisher)
                except SQLAlchemyError as exc:
                    logger.error(
                        "Document worker outbox relay database operation failed (%s)",
                        type(exc).__name__,
                    )

        outbox_thread = Thread(
            target=_outbox_relay_loop, name="doc-outbox-relay", daemon=True
        )
        outbox_thread.start()
    try:
        while True:
            try:
                run_once(SessionLocal, storage, config, publisher=publisher)
            except SQLAlchemyError as exc:
                logger.error("Document worker database operation failed (%s)", type(exc).__name__)
                if args.once:
                    return 1
            if args.once:
                return 0
            sleep(poll_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        stop_outbox.set()
        if outbox_thread is not None:
            outbox_thread.join(timeout=5)
        if http_client is not None:
            http_client.close()
        from app.modules.versions.idp_runner import close_external_ocr_client

        close_external_ocr_client()


if __name__ == "__main__":
    raise SystemExit(main())
