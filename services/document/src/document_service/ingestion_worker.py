import logging
import random
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from document_service.ai_client import (
    AIClient,
    AIClientError,
    AIConfigurationError,
    AIIdempotencyConflict,
    AIJobResult,
    AIJobStatus,
    AIProtocolError,
    AIRequestRejected,
    IngestionRequest,
)
from document_service.config import Settings, settings
from document_service.contracts.dto import DocumentLifecycle, FileStatus, IngestionStatus
from document_service.db import Database, transaction
from document_service.models import Document, DocumentVersion, IngestionJob
from document_service.repository import DocumentConflict, DocumentRepository
from document_service.storage.interface import (
    ObjectNotFound,
    StorageBackend,
    StorageError,
    StorageMetadata,
)
from document_service.upload_policy import (
    InvalidUploadContent,
    UploadStreamNotRewindable,
    UploadTooLarge,
    inspect_upload_content,
)
from document_service.upload_security import MalwareDetected, MalwareScanner, UploadSecurityError

_LOGGER = logging.getLogger(__name__)
_IDEMPOTENCY_REVIEW_REQUIRED = "AI_IDEMPOTENCY_CONFLICT_REVIEW"


@dataclass(frozen=True)
class ClaimedIngestion:
    job_id: UUID
    version_id: UUID
    document_id: UUID
    idempotency_key: str
    ai_job_id: str | None
    lease_token: UUID
    attempt_number: int


@dataclass(frozen=True)
class RecoverableUpload:
    document_id: UUID
    version_id: UUID
    storage_key: str
    original_filename: str
    mime_type: str


class IngestionStore(Protocol):
    def claim_next(self, now: datetime, lease_seconds: int) -> ClaimedIngestion | None: ...

    def hold_for_reconciliation(
        self, item: ClaimedIngestion, *, ai_job_id: str | None, now: datetime
    ) -> bool: ...

    def defer(
        self,
        item: ClaimedIngestion,
        *,
        next_action_at: datetime,
        error_code: str | None,
        ai_job_id: str | None = None,
    ) -> bool: ...

    def finish(
        self,
        item: ClaimedIngestion,
        result: AIJobResult,
        *,
        now: datetime,
    ) -> bool: ...

    def fail_confirmed(
        self,
        item: ClaimedIngestion,
        *,
        error_code: str,
        now: datetime,
        ai_job_id: str | None = None,
    ) -> bool: ...

    def stale_uploads(self, cutoff: datetime, *, limit: int) -> list[RecoverableUpload]: ...

    def recover_upload(self, upload: RecoverableUpload, metadata: StorageMetadata) -> bool: ...

    def fail_recovered_upload(self, upload: RecoverableUpload) -> bool: ...

    def fail_missing_upload(self, upload: RecoverableUpload) -> bool: ...


class SqlAlchemyIngestionStore:
    def __init__(self, database: Database):
        self._database = database

    def claim_next(self, now: datetime, lease_seconds: int) -> ClaimedIngestion | None:
        lease_token = uuid4()
        with self._database.session_factory()() as session, transaction(session):
            statement = (
                select(IngestionJob)
                .where(
                    IngestionJob.next_action_at <= now,
                    or_(
                        IngestionJob.status == IngestionStatus.PENDING.value,
                        and_(
                            IngestionJob.status == IngestionStatus.PROCESSING.value,
                            or_(
                                IngestionJob.lease_until.is_(None),
                                IngestionJob.lease_until <= now,
                            ),
                        ),
                    ),
                    IngestionJob.error_code.is_distinct_from(_IDEMPOTENCY_REVIEW_REQUIRED),
                )
                .order_by(
                    IngestionJob.next_action_at,
                    IngestionJob.created_at,
                    IngestionJob.id,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            job = session.scalar(statement)
            if job is None:
                return None
            version = session.scalar(
                select(DocumentVersion)
                .where(DocumentVersion.id == job.version_id)
                .with_for_update()
            )
            document = (
                session.get(Document, version.document_id, with_for_update=True)
                if version is not None
                else None
            )
            if (
                version is None
                or document is None
                or version.file_status != FileStatus.STORED.value
                or document.status != DocumentLifecycle.ACTIVE.value
            ):
                job.status = IngestionStatus.FAILED.value
                job.error_code = "SOURCE_NOT_ELIGIBLE"
                job.completed_at = now
                job.updated_at = now
                job.lease_token = None
                job.lease_until = None
                return None

            job.status = IngestionStatus.PROCESSING.value
            job.attempt_number += 1
            job.lease_token = lease_token
            job.lease_until = now + timedelta(seconds=lease_seconds)
            job.updated_at = now
            session.flush()
            return ClaimedIngestion(
                job_id=job.id,
                version_id=version.id,
                document_id=document.id,
                idempotency_key=job.idempotency_key,
                ai_job_id=job.ai_job_id,
                lease_token=lease_token,
                attempt_number=job.attempt_number,
            )

    def stale_uploads(self, cutoff: datetime, *, limit: int) -> list[RecoverableUpload]:
        with self._database.session_factory()() as session:
            statement = (
                select(DocumentVersion)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    DocumentVersion.file_status == FileStatus.UPLOADING.value,
                    DocumentVersion.storage_key.is_not(None),
                    DocumentVersion.original_filename.is_not(None),
                    DocumentVersion.mime_type.is_not(None),
                    DocumentVersion.created_at <= cutoff,
                    Document.status == DocumentLifecycle.ACTIVE.value,
                )
                .order_by(DocumentVersion.created_at, DocumentVersion.id)
                .limit(limit)
                .with_for_update(skip_locked=True, of=DocumentVersion)
            )
            versions = session.scalars(statement).all()
            return [
                RecoverableUpload(
                    document_id=version.document_id,
                    version_id=version.id,
                    storage_key=version.storage_key,
                    original_filename=version.original_filename,
                    mime_type=version.mime_type,
                )
                for version in versions
                if version.storage_key and version.original_filename and version.mime_type
            ]

    def recover_upload(self, upload: RecoverableUpload, metadata: StorageMetadata) -> bool:
        try:
            with self._database.session_factory()() as session:
                DocumentRepository(session).finalize_upload(
                    document_id=upload.document_id,
                    version_id=upload.version_id,
                    size_bytes=metadata.size_bytes,
                    sha256=metadata.sha256,
                )
            return True
        except DocumentConflict:
            return False

    def fail_recovered_upload(self, upload: RecoverableUpload) -> bool:
        with self._database.session_factory()() as session:
            repository = DocumentRepository(session)
            before = session.scalar(
                select(DocumentVersion.file_status).where(
                    DocumentVersion.id == upload.version_id,
                    DocumentVersion.document_id == upload.document_id,
                )
            )
            repository.fail_recovered_upload(
                document_id=upload.document_id,
                version_id=upload.version_id,
            )
            return before == FileStatus.UPLOADING.value

    def fail_missing_upload(self, upload: RecoverableUpload) -> bool:
        with self._database.session_factory()() as session:
            before = session.scalar(
                select(DocumentVersion.file_status).where(
                    DocumentVersion.id == upload.version_id,
                    DocumentVersion.document_id == upload.document_id,
                )
            )
            DocumentRepository(session).fail_upload(
                document_id=upload.document_id,
                version_id=upload.version_id,
            )
            return before == FileStatus.UPLOADING.value

    def defer(
        self,
        item: ClaimedIngestion,
        *,
        next_action_at: datetime,
        error_code: str | None,
        ai_job_id: str | None = None,
    ) -> bool:
        with self._database.session_factory()() as session, transaction(session):
            job = self._locked_job(session, item)
            if job is None:
                return False
            if ai_job_id is not None:
                job.ai_job_id = ai_job_id
            job.status = (
                IngestionStatus.PROCESSING.value if job.ai_job_id else IngestionStatus.PENDING.value
            )
            job.error_code = error_code
            job.next_action_at = next_action_at
            job.updated_at = datetime.now(UTC)
            job.lease_token = None
            job.lease_until = None
            return True

    def hold_for_reconciliation(
        self, item: ClaimedIngestion, *, ai_job_id: str | None, now: datetime
    ) -> bool:
        with self._database.session_factory()() as session, transaction(session):
            job = self._locked_job(session, item)
            if job is None:
                return False
            if ai_job_id is not None:
                job.ai_job_id = ai_job_id
            job.status = IngestionStatus.PROCESSING.value
            job.error_code = _IDEMPOTENCY_REVIEW_REQUIRED
            job.updated_at = now
            job.lease_token = None
            job.lease_until = None
            # Keep next_action_at as historical scheduling data; the hold marker, not a timer,
            # is what excludes this job from every automatic claim.
            return True

    def finish(self, item: ClaimedIngestion, result: AIJobResult, *, now: datetime) -> bool:
        with self._database.session_factory()() as session, transaction(session):
            job = self._locked_job(session, item)
            if job is None:
                return False
            version = session.scalar(
                select(DocumentVersion)
                .where(DocumentVersion.id == item.version_id)
                .with_for_update()
            )
            document = (
                session.get(Document, item.document_id, with_for_update=True)
                if version is not None
                else None
            )
            if (
                version is None
                or document is None
                or version.document_id != item.document_id
                or version.file_status != FileStatus.STORED.value
            ):
                job.status = IngestionStatus.FAILED.value
                job.error_code = "SOURCE_NOT_ELIGIBLE"
                job.completed_at = now
            else:
                job.ai_job_id = result.remote_job_id
                job.status = IngestionStatus.SUCCEEDED.value
                job.index_ref = result.index_ref
                job.error_code = None
                job.completed_at = now
                if document.status == DocumentLifecycle.ACTIVE.value:
                    active = (
                        session.get(DocumentVersion, document.active_rag_version_id)
                        if document.active_rag_version_id is not None
                        else None
                    )
                    if active is None or version.version_number > active.version_number:
                        document.active_rag_version_id = version.id
                        document.updated_at = now
            job.updated_at = now
            job.lease_token = None
            job.lease_until = None
            return True

    def fail_confirmed(
        self,
        item: ClaimedIngestion,
        *,
        error_code: str,
        now: datetime,
        ai_job_id: str | None = None,
    ) -> bool:
        with self._database.session_factory()() as session, transaction(session):
            job = self._locked_job(session, item)
            if job is None:
                return False
            if ai_job_id is not None:
                job.ai_job_id = ai_job_id
            job.status = IngestionStatus.FAILED.value
            job.error_code = _safe_error_code(error_code)
            job.completed_at = now
            job.updated_at = now
            job.lease_token = None
            job.lease_until = None
            return True

    @staticmethod
    def _locked_job(session: Session, item: ClaimedIngestion) -> IngestionJob | None:
        return session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.id == item.job_id,
                IngestionJob.status == IngestionStatus.PROCESSING.value,
                IngestionJob.lease_token == item.lease_token,
            )
            .with_for_update()
        )


class IngestionWorker:
    def __init__(
        self,
        store: IngestionStore,
        ai_client: AIClient,
        configuration: Settings = settings,
        *,
        storage: StorageBackend | None = None,
        upload_scanner: MalwareScanner | None = None,
        monotonic=time.monotonic,
        random_uniform=random.uniform,
    ):
        self._store = store
        self._ai_client = ai_client
        self._configuration = configuration
        self._storage = storage
        self._upload_scanner = upload_scanner
        self._monotonic = monotonic
        self._random_uniform = random_uniform
        self._failures: deque[float] = deque()
        self._circuit_open_until = 0.0
        self._last_upload_recovery = 0.0

    async def run_once(self) -> bool:
        recovered_upload = await self._recover_uploads_if_due()
        if self._monotonic() < self._circuit_open_until:
            return recovered_upload
        now = datetime.now(UTC)
        item = self._store.claim_next(now, self._configuration.worker_lease_seconds)
        if item is None:
            return recovered_upload
        request = IngestionRequest(
            local_job_id=item.job_id,
            document_id=item.document_id,
            version_id=item.version_id,
            idempotency_key=item.idempotency_key,
            correlation_id=uuid5(NAMESPACE_URL, f"document-ingestion:{item.job_id}"),
        )
        try:
            result = (
                await self._ai_client.poll_ingestion(request, item.ai_job_id)
                if item.ai_job_id is not None
                else await self._ai_client.submit_ingestion(request)
            )
            self._validate_result(item, result)
        except AIIdempotencyConflict:
            # A 409 cannot prove whether the remote execution already exists; freeze this
            # execution for reconciliation and never create a replacement idempotency key.
            _LOGGER.error(
                "Document ingestion requires operator reconciliation job_id=%s error_code=%s",
                item.job_id,
                _IDEMPOTENCY_REVIEW_REQUIRED,
            )
            self._store.hold_for_reconciliation(
                item,
                ai_job_id=item.ai_job_id,
                now=datetime.now(UTC),
            )
            self._record_success()
            return True
        except AIRequestRejected:
            _LOGGER.warning(
                "Document ingestion failed job_id=%s error_code=AI_REQUEST_REJECTED", item.job_id
            )
            self._store.fail_confirmed(
                item,
                error_code="AI_REQUEST_REJECTED",
                now=datetime.now(UTC),
            )
            self._record_success()
            return True
        except AIClientError as error:
            delay = self._retry_delay(
                item.attempt_number, getattr(error, "retry_after_seconds", None)
            )
            error_code = _safe_worker_error(error)
            _LOGGER.warning(
                "Document ingestion deferred job_id=%s error_code=%s retry_seconds=%.1f",
                item.job_id,
                error_code,
                delay,
            )
            self._store.defer(
                item,
                next_action_at=datetime.now(UTC) + timedelta(seconds=delay),
                error_code=error_code,
            )
            self._record_failure()
            return True

        if result.status in {AIJobStatus.ACCEPTED, AIJobStatus.PROCESSING}:
            delay = self._poll_delay(item.attempt_number, result.retry_after_seconds)
            self._store.defer(
                item,
                next_action_at=datetime.now(UTC) + timedelta(seconds=delay),
                error_code=None,
                ai_job_id=result.remote_job_id,
            )
            _LOGGER.info(
                "Document ingestion accepted job_id=%s remote_status=%s next_poll_seconds=%.1f",
                item.job_id,
                result.status.value,
                delay,
            )
            self._record_success()
            return True
        if result.status == AIJobStatus.FAILED:
            error_code = _safe_error_code(result.error_code or "AI_INGESTION_FAILED")
            _LOGGER.warning(
                "Document ingestion failed job_id=%s error_code=%s",
                item.job_id,
                error_code,
            )
            self._store.fail_confirmed(
                item,
                error_code=error_code,
                ai_job_id=result.remote_job_id,
                now=datetime.now(UTC),
            )
            self._record_success()
            return True
        self._store.finish(item, result, now=datetime.now(UTC))
        _LOGGER.info("Document ingestion completed job_id=%s", item.job_id)
        self._record_success()
        return True

    async def _recover_uploads_if_due(self) -> bool:
        if self._storage is None or self._upload_scanner is None:
            return False
        now_monotonic = self._monotonic()
        if (
            now_monotonic
            < self._last_upload_recovery
            + self._configuration.worker_upload_recovery_interval_seconds
        ):
            return False
        self._last_upload_recovery = now_monotonic
        cutoff = datetime.now(UTC) - timedelta(
            seconds=self._configuration.worker_upload_recovery_grace_seconds
        )
        candidates = self._store.stale_uploads(cutoff, limit=20)
        recovered_any = False
        for upload in candidates:
            try:
                stream = self._storage.open_read(upload.storage_key)
            except ObjectNotFound:
                # fail_upload locks and rechecks state before clearing the key; a concurrent publish wins.
                self._store.fail_missing_upload(upload)
                continue
            except StorageError:
                continue

            try:
                try:
                    inspection = inspect_upload_content(
                        upload.original_filename,
                        stream,
                        maximum_size_bytes=self._configuration.max_upload_size_bytes,
                        max_ooxml_entries=self._configuration.max_ooxml_entries,
                        max_ooxml_uncompressed_bytes=self._configuration.max_ooxml_uncompressed_bytes,
                        max_ooxml_entry_bytes=self._configuration.max_ooxml_entry_bytes,
                        max_ooxml_compression_ratio=self._configuration.max_ooxml_compression_ratio,
                    )
                    if inspection.mime_type != upload.mime_type:
                        raise InvalidUploadContent("Stored upload MIME no longer matches its bytes")
                    await self._upload_scanner.scan(
                        stream,
                        filename=upload.original_filename,
                        mime_type=inspection.mime_type,
                    )
                except (InvalidUploadContent, UploadTooLarge, MalwareDetected):
                    self._store.fail_recovered_upload(upload)
                    continue
                except UploadStreamNotRewindable:
                    continue
                except UploadSecurityError:
                    continue
                finally:
                    stream.close()
                metadata = self._storage.metadata(upload.storage_key)
                if metadata.size_bytes != inspection.size_bytes:
                    self._store.fail_recovered_upload(upload)
                    continue
                recovered_any = self._store.recover_upload(upload, metadata) or recovered_any
            except StorageError:
                continue
        return recovered_any

    async def run_forever(self, *, idle_sleep_seconds: float = 1.0) -> None:
        while True:
            worked = await self.run_once()
            if not worked:
                await __import__("asyncio").sleep(idle_sleep_seconds)

    def _retry_delay(self, attempt_number: int, retry_after: int | None) -> float:
        if retry_after is not None and retry_after > 0:
            return min(float(retry_after), float(self._configuration.worker_backoff_max_seconds))
        base = self._configuration.worker_backoff_min_seconds
        maximum = self._configuration.worker_backoff_max_seconds
        exponent = min(max(0, attempt_number - 1), maximum.bit_length())
        cap = min(base * (2**exponent), maximum)
        return self._random_uniform(max(0.5, cap / 2), float(cap))

    def _poll_delay(self, attempt_number: int, retry_after: int | None) -> float:
        if retry_after is not None and retry_after > 0:
            return min(float(retry_after), float(self._configuration.worker_poll_max_seconds))
        base = self._configuration.worker_poll_min_seconds
        maximum = self._configuration.worker_poll_max_seconds
        exponent = min(max(0, attempt_number - 1), maximum.bit_length())
        cap = min(base * (2**exponent), maximum)
        return self._random_uniform(max(0.5, cap / 2), float(cap))

    def _record_failure(self) -> None:
        now = self._monotonic()
        self._failures.append(now)
        while (
            self._failures
            and self._failures[0] < now - self._configuration.worker_circuit_window_seconds
        ):
            self._failures.popleft()
        if len(self._failures) >= self._configuration.worker_circuit_failure_threshold:
            self._circuit_open_until = now + self._configuration.worker_circuit_cooldown_seconds
            _LOGGER.warning(
                "Document AI circuit opened cooldown_seconds=%s",
                self._configuration.worker_circuit_cooldown_seconds,
            )

    def _record_success(self) -> None:
        self._failures.clear()
        self._circuit_open_until = 0.0

    @staticmethod
    def _validate_result(item: ClaimedIngestion, result: AIJobResult) -> None:
        if (
            result.local_job_id != item.job_id
            or result.document_id != item.document_id
            or result.version_id != item.version_id
            or not result.remote_job_id
        ):
            raise AIProtocolError("AI response identity does not match the claimed job")
        if result.status == AIJobStatus.SUCCEEDED and (
            not result.index_ready or not _valid_index_ref(result.index_ref)
        ):
            raise AIProtocolError("AI success is missing verified index readiness")


def _safe_error_code(value: str) -> str:
    normalized = "".join(
        character for character in value.upper() if character.isalnum() or character == "_"
    )
    return normalized[:80] or "AI_INGESTION_FAILED"


def _safe_worker_error(error: AIClientError) -> str:
    if isinstance(error, AIConfigurationError):
        return "AI_CONFIGURATION_UNAVAILABLE"
    if isinstance(error, AIProtocolError):
        return "AI_RESPONSE_UNVERIFIED"
    if isinstance(error, AIIdempotencyConflict):
        return "AI_IDEMPOTENCY_CONFLICT"
    if isinstance(error, AIRequestRejected):
        return "AI_REQUEST_REJECTED"
    return "AI_DEPENDENCY_UNAVAILABLE"


def _valid_index_ref(value: str | None) -> bool:
    return (
        bool(value)
        and len(value) <= 512
        and all(character.isprintable() and character not in "\r\n\x7f" for character in value)
    )
