from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from idp.config import ParseConfig, RouterConfig
from idp.ingest import ingest_file
from idp.input.validation import InputError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import error_fields, logger
from app.config import Settings
from app.integrations.http import service_headers
from app.modules.indexing.builder import build_and_publish_version
from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus
from app.modules.indexing.ingestion_router import IngestionSubmit, _validated_file_reference
from app.runtime.rag_runtime import RagRuntime

_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_MIME_SUFFIX = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "text/plain": ".txt",
    "text/markdown": ".md",
}


class _RetryableSourceError(Exception):
    pass


class _RejectedSourceError(Exception):
    def __init__(self, event: str) -> None:
        self.event = event


@dataclass(frozen=True)
class _ClaimedJob:
    id: UUID
    run_id: UUID
    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    file_url: str
    file_headers: dict[str, str]


class _CanonicalDocument:
    def __init__(self, document_id: UUID, version_id: UUID, artifact: dict):
        self.document_id = document_id
        self.version_id = version_id
        self.artifact = artifact

    async def canonical_artifact(self, grant, _correlation_id: str) -> dict:
        if (grant.document_id, grant.document_version_id) != (self.document_id, self.version_id):
            raise AppError(503)
        return self.artifact

    def document_name(self, _version_id: UUID) -> str:
        return "Tài liệu lớp học"


def _canonical_rejection_event(report: object) -> str:
    if not isinstance(report, dict):
        return "ingestion_canonical_report_rejected"
    if report.get("ingestion_pass") is not True:
        return "ingestion_canonical_structure_rejected"
    if report.get("ingestion_quality_pass") is not True:
        return "ingestion_canonical_quality_rejected"
    if report.get("ingestion_review_assisted_pass") is not True:
        return "ingestion_canonical_review_rejected"
    if report.get("output_validation_errors"):
        return "ingestion_canonical_output_validation_rejected"
    return "ingestion_canonical_publish_policy_rejected"


def _canonical_publish_allowed(
    report: object,
    *,
    allow_review_assisted_partial_publish: bool,
    relax_quality_gate: bool = False,
) -> bool:
    if not isinstance(report, dict):
        return False
    if report.get("ingestion_auto_publish_pass") is True:
        return True
    if relax_quality_gate:
        return bool(
            report.get("ingestion_pass") is True
            and isinstance(report.get("output_validation_errors"), list)
            and not report["output_validation_errors"]
        )
    return bool(
        allow_review_assisted_partial_publish
        and report.get("ingestion_pass") is True
        and report.get("ingestion_quality_pass") is True
        and report.get("ingestion_review_assisted_pass") is True
        and isinstance(report.get("output_validation_errors"), list)
        and not report["output_validation_errors"]
    )


def _canonical_quality_detail_event(audit: object) -> str:
    quality = audit.get("quality") if isinstance(audit, dict) else None
    if not isinstance(quality, dict):
        return "ingestion_canonical_quality_rejected"
    formula_count = quality.get("formula_count")
    formulas_valid = quality.get("formulas_valid")
    if (
        type(formula_count) is int
        and type(formulas_valid) is int
        and formula_count > 0
        and formulas_valid < formula_count
    ):
        return "ingestion_canonical_quality_formula_rejected"
    if quality.get("layout_review_pages"):
        return "ingestion_canonical_quality_layout_rejected"
    review_codes = quality.get("review_codes")
    if isinstance(review_codes, dict):
        low_confidence_codes = {
            "LOW_CONFIDENCE",
            "OCR_LOW_CONFIDENCE",
            "TEXT_OCR_RECOVERY_LOW_CONFIDENCE",
        }
        if any(
            type(review_codes.get(code)) is int and review_codes[code] > 0
            for code in low_confidence_codes
        ):
            return "ingestion_canonical_quality_text_confidence_rejected"
        if type(review_codes.get("TEXT_OCR_RECOVERY_LOW_QUALITY")) is int and review_codes[
            "TEXT_OCR_RECOVERY_LOW_QUALITY"
        ] > 0:
            return "ingestion_canonical_quality_text_recovery_rejected"
        if type(review_codes.get("VLM_UNSCORED_REVIEW")) is int and review_codes[
            "VLM_UNSCORED_REVIEW"
        ] > 0:
            return "ingestion_canonical_quality_text_unscored_rejected"
    text_review_blocks = quality.get("text_review_blocks")
    if type(text_review_blocks) is int and text_review_blocks > 0:
        return "ingestion_canonical_quality_text_rejected"
    pages = quality.get("page_quality")
    if isinstance(pages, list) and any(
        isinstance(page, dict) and page.get("status") not in {"ok", "blank"}
        for page in pages
    ):
        return "ingestion_canonical_quality_page_rejected"
    return "ingestion_canonical_quality_rejected"


def recover_stale_ingestion_jobs(database: Database, stale_after_seconds: int) -> int:
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=stale_after_seconds)
    with database.SessionLocal.begin() as session:
        rows = session.scalars(
            update(IngestionJob)
            .where(
                IngestionJob.status == IngestionJobStatus.PROCESSING,
                IngestionJob.heartbeat_at <= cutoff,
            )
            .values(
                status=IngestionJobStatus.ACCEPTED,
                run_id=None,
                heartbeat_at=now,
                next_action_at=now,
            )
            .returning(IngestionJob.id)
        ).all()
    return len(rows)


def _claim_next(database: Database, now: datetime) -> _ClaimedJob | None:
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.status == IngestionJobStatus.ACCEPTED,
                IngestionJob.next_action_at <= now,
            )
            .order_by(IngestionJob.next_action_at, IngestionJob.created_at, IngestionJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return None
        run_id = uuid4()
        row.status = IngestionJobStatus.PROCESSING
        row.run_id = run_id
        row.heartbeat_at = now
        row.attempts += 1
        return _ClaimedJob(
            id=row.id,
            run_id=run_id,
            local_job_id=row.local_job_id,
            document_id=row.document_id,
            version_id=row.version_id,
            file_url=row.file_url,
            file_headers=dict(row.file_headers),
        )


def _heartbeat(database: Database, claim: _ClaimedJob) -> bool:
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        updated = session.execute(
            update(IngestionJob)
            .where(
                IngestionJob.id == claim.id,
                IngestionJob.status == IngestionJobStatus.PROCESSING,
                IngestionJob.run_id == claim.run_id,
            )
            .values(heartbeat_at=now)
        )
    return updated.rowcount == 1


def _finish_failed(
    database: Database,
    claim: _ClaimedJob,
    error_code: str,
) -> bool:
    with database.SessionLocal.begin() as session:
        updated = session.execute(
            update(IngestionJob)
            .where(
                IngestionJob.id == claim.id,
                IngestionJob.status == IngestionJobStatus.PROCESSING,
                IngestionJob.run_id == claim.run_id,
            )
            .values(
                status=IngestionJobStatus.FAILED,
                run_id=None,
                error_code=error_code,
                index_ref=None,
                next_action_at=datetime.now(UTC),
            )
        )
    return updated.rowcount == 1


def _schedule_retry(database: Database, claim: _ClaimedJob, settings: Settings) -> bool:
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.id == claim.id,
                IngestionJob.status == IngestionJobStatus.PROCESSING,
                IngestionJob.run_id == claim.run_id,
            )
            .with_for_update()
        )
        if row is None:
            return False
        exponent_cap = (settings.ai_ingestion_backoff_max_seconds // settings.ai_ingestion_backoff_min_seconds).bit_length()
        exponent = min(max(row.attempts - 1, 0), exponent_cap)
        delay = min(
            settings.ai_ingestion_backoff_max_seconds,
            settings.ai_ingestion_backoff_min_seconds * (2**exponent),
        )
        row.status = IngestionJobStatus.ACCEPTED
        row.run_id = None
        row.heartbeat_at = now
        row.next_action_at = now + timedelta(seconds=delay)
        return True


async def _heartbeat_loop(
    database: Database, claim: _ClaimedJob, interval: float, lease_lost: asyncio.Event
) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            if not await run_in_threadpool(_heartbeat, database, claim):
                lease_lost.set()
                return
        except SQLAlchemyError:
            lease_lost.set()
            return


async def _download_and_parse(
    claim: _ClaimedJob,
    settings: Settings,
    client: httpx.AsyncClient,
    correlation_id: str,
) -> dict:
    payload = IngestionSubmit(
        local_job_id=claim.local_job_id,
        document_id=claim.document_id,
        version_id=claim.version_id,
        file_url=claim.file_url,
        file_headers=claim.file_headers,
    )
    file_url, file_headers = _validated_file_reference(payload, settings)
    headers = service_headers(
        settings,
        correlation_id,
        audience="document",
        scope="document:file:read",
    )
    headers.update(file_headers)
    headers["Accept"] = "application/octet-stream"
    content_type = ""
    digest = hashlib.sha256()
    size = 0
    with tempfile.TemporaryDirectory(prefix="lumi-ai-ingest-") as temporary_dir:
        source_path = Path(temporary_dir) / "source.bin"
        try:
            async with client.stream(
                "GET",
                file_url,
                headers=headers,
                timeout=httpx.Timeout(settings.ai_ingestion_timeout_seconds),
                follow_redirects=False,
            ) as response:
                if response.status_code in {408, 425, 429} or response.status_code >= 500:
                    raise _RetryableSourceError
                if response.status_code != 200:
                    raise _RejectedSourceError("ingestion_source_http_rejected")
                if response.headers.get("X-Correlation-ID") != correlation_id:
                    raise _RetryableSourceError
                raw_size = response.headers.get("Content-Length")
                if raw_size is not None and (
                    not raw_size.isascii() or not raw_size.isdigit() or int(raw_size) > settings.ai_ingestion_max_file_bytes
                ):
                    raise _RejectedSourceError("ingestion_source_metadata_rejected")
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                suffix = _MIME_SUFFIX.get(content_type)
                if suffix is None:
                    raise _RejectedSourceError("ingestion_source_metadata_rejected")
                source_path = source_path.with_suffix(suffix)
                with source_path.open("wb") as target:
                    async for chunk in response.aiter_bytes(64 * 1024):
                        size += len(chunk)
                        if size > settings.ai_ingestion_max_file_bytes:
                            raise _RejectedSourceError("ingestion_source_metadata_rejected")
                        digest.update(chunk)
                        target.write(chunk)
                expected_hash = response.headers.get("X-Content-SHA256", "")
                if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_hash) or digest.hexdigest() != expected_hash.lower():
                    raise _RejectedSourceError("ingestion_source_checksum_rejected")
        except httpx.RequestError:
            raise _RetryableSourceError from None

        output_dir = Path(temporary_dir) / "canonical"
        parse_config = (
            ParseConfig(
                router=RouterConfig(
                    vlm_mode="off",
                    enable_region_recovery=False,
                    enable_ruled_tables=False,
                    ocr_visual_pages=True,
                )
            )
            if settings.ai_ocr_backend == "external" and settings.ai_ocr_visual_pages
            else None
        )
        try:
            report = await run_in_threadpool(
                partial(
                    ingest_file,
                    source_path,
                    output_dir,
                    vlm_mode="off",
                    config=parse_config,
                )
            )
        except InputError as exc:
            raise _RejectedSourceError("ingestion_canonical_input_rejected") from exc
        if not _canonical_publish_allowed(
            report,
            allow_review_assisted_partial_publish=(
                settings.ai_ingestion_allow_review_assisted_partial_publish
            ),
            relax_quality_gate=settings.ai_ingestion_relax_quality_gate,
        ):
            rejection_event = _canonical_rejection_event(report)
            if rejection_event == "ingestion_canonical_quality_rejected":
                audit_path = report.get("ingestion_report_path") if isinstance(report, dict) else None
                if isinstance(audit_path, str) and audit_path:
                    try:
                        resolved_output = output_dir.resolve(strict=True)
                        resolved_audit = Path(audit_path).resolve(strict=True)
                        if resolved_audit.parent == resolved_output and resolved_audit.is_file():
                            audit = json.loads(resolved_audit.read_text(encoding="utf-8"))
                            rejection_event = _canonical_quality_detail_event(audit)
                    except (OSError, ValueError, TypeError):
                        pass
            raise _RejectedSourceError(rejection_event)
        if report.get("ingestion_auto_publish_pass") is not True:
            # The canonical projection and retrieval corpus retain held markers and
            # exclude their text; this mode publishes only the reviewed projection.
            logger.info("ingestion_partial_publish_review_blocks")
        canonical_path = Path(report.get("canonical_path", ""))
        try:
            resolved_output = output_dir.resolve(strict=True)
            resolved_canonical = canonical_path.resolve(strict=True)
            if resolved_canonical.parent != resolved_output or not resolved_canonical.is_file():
                raise _RejectedSourceError("ingestion_canonical_output_rejected")
            artifact = json.loads(resolved_canonical.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raise _RejectedSourceError("ingestion_canonical_output_rejected") from None
        if not isinstance(artifact, dict) or artifact.get("schema_version") not in {
            "idp-canonical-1",
            "idp-canonical-2",
        }:
            raise _RejectedSourceError("ingestion_canonical_schema_rejected")
        return artifact


async def process_next_ingestion_job(
    database: Database,
    runtime: RagRuntime,
    settings: Settings,
    client: httpx.AsyncClient,
    correlation_id: str,
) -> dict[str, int]:
    from idp.backends.text_ocr import configure_external_ocr

    if settings.ai_ocr_backend == "external":
        try:
            configure_external_ocr(runtime.external_ocr_backend(), required=True)
        except AppError:
            return {
                "ingestion_completed": 0,
                "ingestion_failed": 0,
                "ingestion_retried": 0,
                "ingestion_blocked": 1,
            }
    elif settings.cloud_run_iam_auth_enabled:
        # Native deterministic extraction may proceed. Every OCR entry point
        # raises through this port, so scanned/layout content never falls back
        # to local Tesseract in Cloud Run.
        configure_external_ocr(None, required=True)
    else:
        configure_external_ocr(None, required=False)
    claim = await run_in_threadpool(_claim_next, database, datetime.now(UTC))
    if claim is None:
        return {"ingestion_completed": 0, "ingestion_failed": 0, "ingestion_retried": 0}
    lease_lost = asyncio.Event()
    heartbeat = asyncio.create_task(
        _heartbeat_loop(
            database,
            claim,
            max(1.0, min(settings.ai_worker_poll_seconds, settings.ai_stale_operation_seconds / 3)),
            lease_lost,
        )
    )
    counts = {"ingestion_completed": 0, "ingestion_failed": 0, "ingestion_retried": 0}
    retry_stage = "source"
    try:
        artifact = await _download_and_parse(claim, settings, client, correlation_id)
        if lease_lost.is_set():
            return counts
        retry_stage = "index"
        outcome = await build_and_publish_version(
            database,
            runtime,
            _CanonicalDocument(claim.document_id, claim.version_id, artifact),
            document_id=claim.document_id,
            document_version_id=claim.version_id,
            correlation_id=correlation_id,
            ingestion_fence=(claim.id, claim.run_id),
        )
        if outcome in {"published", "already_ready"}:
            counts["ingestion_completed"] = 1
        else:
            logger.warning("ingestion_index_not_ready")
            if await run_in_threadpool(
                _finish_failed, database, claim, "INDEXING_NOT_READY"
            ):
                counts["ingestion_failed"] = 1
    except _RetryableSourceError:
        logger.warning("ingestion_source_retry")
        if await run_in_threadpool(_schedule_retry, database, claim, settings):
            counts["ingestion_retried"] = 1
    except AppError as exc:
        if exc.status_code == 409:
            return counts
        if exc.status_code == 503:
            event = (
                "ingestion_source_dependency_retry"
                if retry_stage == "source"
                else "ingestion_index_dependency_retry"
            )
            logger.warning(event)
            if await run_in_threadpool(_schedule_retry, database, claim, settings):
                counts["ingestion_retried"] = 1
        else:
            logger.warning("ingestion_app_rejected")
            if await run_in_threadpool(
                _finish_failed, database, claim, "INGESTION_REJECTED"
            ):
                counts["ingestion_failed"] = 1
    except _RejectedSourceError as exc:
        logger.warning(exc.event)
        if await run_in_threadpool(
            _finish_failed, database, claim, "INGESTION_REJECTED"
        ):
            counts["ingestion_failed"] = 1
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        print(
            f"INGEST_RUNTIME_ERR type={type(exc).__name__} err={str(exc)[:250]}",
            file=sys.stderr,
            flush=True,
        )
        logger.warning("ingestion_runtime_rejected", extra=error_fields(exc))
        if await run_in_threadpool(
            _finish_failed, database, claim, "INGESTION_REJECTED"
        ):
            counts["ingestion_failed"] = 1
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass
    return counts
