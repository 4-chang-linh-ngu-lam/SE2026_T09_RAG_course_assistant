from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from document_service.contracts.dto import (
    DocumentLifecycle,
    DocumentPage,
    DocumentPageQuery,
    DocumentRead,
    DocumentVersionPage,
    DocumentVersionRead,
    DocumentVersionSummary,
    FileStatus,
    GrantPage,
    GrantRead,
    IngestionJobPage,
    IngestionJobRead,
    IngestionStatus,
)
from document_service.db import transaction
from document_service.models import Document, DocumentGrant, DocumentVersion, IngestionJob
from document_service.pagination import decode_document_cursor, encode_document_cursor
from document_service.storage.interface import StorageMetadata


class DocumentNotFound(Exception):
    pass


class DocumentConflict(Exception):
    pass


class DocumentRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_document(self, document_id: UUID) -> Document | None:
        return self.session.get(Document, document_id)

    def get_owned_document(
        self, document_id: UUID, owner_id: UUID, *, lock: bool = False
    ) -> Document | None:
        statement = select(Document).where(
            Document.id == document_id,
            Document.owner_id == owner_id,
        )
        if lock:
            statement = statement.with_for_update()
        return self.session.scalar(statement)

    def get_grant(self, document_id: UUID, grant_id: UUID) -> DocumentGrant | None:
        return self.session.scalar(
            select(DocumentGrant).where(
                DocumentGrant.id == grant_id,
                DocumentGrant.document_id == document_id,
            )
        )

    def update_title(self, document_id: UUID, owner_id: UUID, title: str) -> None:
        with transaction(self.session):
            document = self.get_owned_document(document_id, owner_id, lock=True)
            if document is None:
                raise DocumentNotFound
            if document.status != DocumentLifecycle.ACTIVE.value:
                raise DocumentConflict
            document.title = title
            document.updated_at = datetime.now(UTC)

    def begin_upload(
        self,
        *,
        owner_id: UUID,
        title: str | None,
        document_id: UUID | None,
        version_id: UUID,
        storage_key: str,
        original_filename: str,
        mime_type: str,
    ) -> tuple[UUID, int]:
        now = datetime.now(UTC)
        try:
            with transaction(self.session):
                if document_id is None:
                    document = Document(
                        id=uuid4(),
                        owner_id=owner_id,
                        title=title or "",
                        status=DocumentLifecycle.ACTIVE.value,
                        created_at=now,
                        updated_at=now,
                    )
                    self.session.add(document)
                    self.session.flush()
                else:
                    document = self.get_owned_document(document_id, owner_id, lock=True)
                    if document is None:
                        raise DocumentNotFound
                    if document.status != DocumentLifecycle.ACTIVE.value:
                        raise DocumentConflict
                    if title is not None:
                        document.title = title

                last_number = self.session.scalar(
                    select(func.max(DocumentVersion.version_number)).where(
                        DocumentVersion.document_id == document.id
                    )
                )
                version_number = int(last_number or 0) + 1
                version = DocumentVersion(
                    id=version_id,
                    document_id=document.id,
                    version_number=version_number,
                    storage_key=storage_key,
                    original_filename=original_filename,
                    mime_type=mime_type,
                    file_status=FileStatus.UPLOADING.value,
                    created_at=now,
                )
                self.session.add(version)
                self.session.flush()
                document.latest_version_id = version.id
                document.updated_at = now
                self.session.flush()
        except IntegrityError as exc:
            raise DocumentConflict from exc
        return document.id, version_number

    def finalize_upload(
        self,
        *,
        document_id: UUID,
        version_id: UUID,
        size_bytes: int,
        sha256: str,
    ) -> UUID:
        now = datetime.now(UTC)
        with transaction(self.session):
            document = self.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if document is None or version is None:
                raise DocumentNotFound
            if (
                document.status != DocumentLifecycle.ACTIVE.value
                or version.file_status != FileStatus.UPLOADING.value
            ):
                raise DocumentConflict
            version.size_bytes = size_bytes
            version.sha256 = sha256
            version.file_status = FileStatus.STORED.value
            version.stored_at = now
            document.updated_at = now
            job = IngestionJob(
                id=uuid4(),
                version_id=version.id,
                idempotency_key=f"document-ingestion:{version.id}:initial",
                status=IngestionStatus.PENDING.value,
                attempt_number=0,
                next_action_at=now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(job)
            self.session.flush()
        return job.id

    def publish_upload(
        self,
        *,
        document_id: UUID,
        version_id: UUID,
        persist_object: Callable[[str], StorageMetadata],
    ) -> tuple[UUID, StorageMetadata]:
        """Publish the local file while its UPLOADING row is locked, then commit metadata/job.

        This deliberately performs only bounded local filesystem I/O inside the transaction;
        no HTTP service call occurs while the database lock is held.
        """
        now = datetime.now(UTC)
        with transaction(self.session):
            document = self.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if document is None or version is None:
                raise DocumentNotFound
            if (
                document.status != DocumentLifecycle.ACTIVE.value
                or version.file_status != FileStatus.UPLOADING.value
                or not version.storage_key
            ):
                raise DocumentConflict
            metadata = persist_object(version.storage_key)
            version.size_bytes = metadata.size_bytes
            version.sha256 = metadata.sha256
            version.file_status = FileStatus.STORED.value
            version.stored_at = now
            document.updated_at = now
            job = IngestionJob(
                id=uuid4(),
                version_id=version.id,
                idempotency_key=f"document-ingestion:{version.id}:initial",
                status=IngestionStatus.PENDING.value,
                attempt_number=0,
                next_action_at=now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(job)
            self.session.flush()
        return job.id, metadata

    def fail_upload(self, *, document_id: UUID, version_id: UUID) -> None:
        with transaction(self.session):
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if version is None or version.file_status != FileStatus.UPLOADING.value:
                return
            # LocalFileStorage only raises when no final object was published.
            version.storage_key = None
            version.file_status = FileStatus.FAILED.value

    def fail_recovered_upload(self, *, document_id: UUID, version_id: UUID) -> None:
        """Quarantine access to a published object without deleting an uncertain reference."""
        with transaction(self.session):
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if version is not None and version.file_status == FileStatus.UPLOADING.value:
                version.file_status = FileStatus.FAILED.value

    def document_read(self, document: Document) -> DocumentRead:
        latest = (
            self.session.get(DocumentVersion, document.latest_version_id)
            if document.latest_version_id is not None
            else None
        )
        active = (
            self.session.get(DocumentVersion, document.active_rag_version_id)
            if document.active_rag_version_id is not None
            else None
        )
        latest_job = None
        if latest is not None:
            latest_job = self.session.scalar(
                select(IngestionJob)
                .where(IngestionJob.version_id == latest.id)
                .order_by(desc(IngestionJob.created_at), desc(IngestionJob.id))
                .limit(1)
            )
        active_job = None
        if active is not None:
            active_job = self.session.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.version_id == active.id,
                    IngestionJob.status == IngestionStatus.SUCCEEDED.value,
                    IngestionJob.index_ref.is_not(None),
                )
                .order_by(desc(IngestionJob.completed_at), desc(IngestionJob.id))
                .limit(1)
            )
        return DocumentRead(
            id=document.id,
            owner_id=document.owner_id,
            title=document.title,
            status=DocumentLifecycle(document.status),
            latest_version=self._version_summary(latest),
            active_rag_version=self._version_summary(active),
            ingestion_status=(
                IngestionStatus(latest_job.status) if latest_job is not None else None
            ),
            rag_ready=(
                document.status == DocumentLifecycle.ACTIVE.value
                and active is not None
                and active.file_status == FileStatus.STORED.value
                and active_job is not None
            ),
            created_at=document.created_at,
            updated_at=document.updated_at,
        )

    def list_owned_documents(self, owner_id: UUID, query: DocumentPageQuery) -> DocumentPage:
        items, next_cursor = self._list_page(
            Document,
            (Document.owner_id == owner_id, Document.status != DocumentLifecycle.DELETED.value),
            cursor=query.cursor,
            limit=query.limit,
            scope=f"owner:{owner_id}",
        )
        return DocumentPage(
            items=[self.document_read(document) for document in items],
            next_cursor=next_cursor,
        )

    def list_classroom_documents(
        self, classroom_id: UUID, query: DocumentPageQuery
    ) -> DocumentPage:
        statement = (
            select(Document)
            .join(DocumentGrant, DocumentGrant.document_id == Document.id)
            .where(
                DocumentGrant.classroom_id == classroom_id,
                DocumentGrant.revoked_at.is_(None),
                Document.status == DocumentLifecycle.ACTIVE.value,
            )
            .distinct()
        )
        items, next_cursor = self._list_statement_page(
            statement,
            Document,
            query.cursor,
            query.limit,
            scope=f"class:{classroom_id}",
        )
        return DocumentPage(
            items=[self.document_read(document) for document in items],
            next_cursor=next_cursor,
        )

    def list_versions(self, document_id: UUID, query: DocumentPageQuery) -> DocumentVersionPage:
        items, next_cursor = self._list_page(
            DocumentVersion,
            (DocumentVersion.document_id == document_id,),
            cursor=query.cursor,
            limit=query.limit,
            scope=f"versions:{document_id}",
        )
        return DocumentVersionPage(
            items=[self.version_read(version) for version in items],
            next_cursor=next_cursor,
        )

    def list_grants(self, document_id: UUID, query: DocumentPageQuery) -> GrantPage:
        items, next_cursor = self._list_page(
            DocumentGrant,
            (DocumentGrant.document_id == document_id,),
            cursor=query.cursor,
            limit=query.limit,
            timestamp_column=DocumentGrant.granted_at,
            scope=f"grants:{document_id}",
        )
        return GrantPage(items=[self.grant_read(grant) for grant in items], next_cursor=next_cursor)

    def list_jobs(self, version_id: UUID, query: DocumentPageQuery) -> IngestionJobPage:
        items, next_cursor = self._list_page(
            IngestionJob,
            (IngestionJob.version_id == version_id,),
            cursor=query.cursor,
            limit=query.limit,
            scope=f"jobs:{version_id}",
        )
        return IngestionJobPage(
            items=[self.job_read(job) for job in items],
            next_cursor=next_cursor,
        )

    def get_version(self, document_id: UUID, version_id: UUID) -> DocumentVersion | None:
        return self.session.scalar(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id,
                DocumentVersion.document_id == document_id,
            )
        )

    def get_job(self, document_id: UUID, version_id: UUID, job_id: UUID) -> IngestionJob | None:
        return self.session.scalar(
            select(IngestionJob)
            .join(DocumentVersion, DocumentVersion.id == IngestionJob.version_id)
            .where(
                DocumentVersion.document_id == document_id,
                IngestionJob.version_id == version_id,
                IngestionJob.id == job_id,
            )
        )

    def latest_job(self, version_id: UUID) -> IngestionJob | None:
        return self.session.scalar(
            select(IngestionJob)
            .where(IngestionJob.version_id == version_id)
            .order_by(desc(IngestionJob.created_at), desc(IngestionJob.id))
            .limit(1)
        )

    def retry_ingestion(
        self,
        document_id: UUID,
        version_id: UUID,
        *,
        idempotency_key: str | None = None,
    ) -> IngestionJob:
        now = datetime.now(UTC)
        with transaction(self.session):
            document = self.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if document is None or version is None:
                raise DocumentNotFound
            if document.status != DocumentLifecycle.ACTIVE.value:
                raise DocumentConflict
            if version.file_status != FileStatus.STORED.value:
                raise DocumentConflict
            key_suffix = idempotency_key or str(uuid4())
            stable_key = f"document-ingestion:{version_id}:retry:{key_suffix}"
            existing = self.session.scalar(
                select(IngestionJob).where(IngestionJob.idempotency_key == stable_key)
            )
            if existing is not None:
                return existing
            latest = self.latest_job(version_id)
            if latest is None or latest.status != IngestionStatus.FAILED.value:
                raise DocumentConflict
            job = IngestionJob(
                id=uuid4(),
                version_id=version_id,
                idempotency_key=stable_key,
                status=IngestionStatus.PENDING.value,
                attempt_number=0,
                next_action_at=now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(job)
            self.session.flush()
        return job

    @staticmethod
    def _ai_rebuild_key(recovery_key: UUID, expected_index_ref: str) -> str:
        identity = sha256(expected_index_ref.encode("utf-8")).hexdigest()
        return f"ai-index-rebuild:{recovery_key}:{identity}"

    def request_ai_index_rebuild(
        self,
        *,
        document_id: UUID,
        version_id: UUID,
        recovery_key: UUID,
        expected_index_ref: str,
    ) -> tuple[IngestionJob, bool]:
        """Create one new Document-owned ingestion execution for a verified AI rebuild."""
        now = datetime.now(UTC)
        prefix = f"ai-index-rebuild:{recovery_key}:"
        idempotency_key = self._ai_rebuild_key(recovery_key, expected_index_ref)
        with transaction(self.session):
            previous = self.session.scalar(
                select(IngestionJob)
                .where(IngestionJob.idempotency_key.like(f"{prefix}%"))
                .with_for_update()
                .limit(1)
            )
            if previous is not None:
                if previous.version_id != version_id or previous.idempotency_key != idempotency_key:
                    raise DocumentConflict
                return previous, False

            document = self.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            version = self.session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.id == version_id,
                    DocumentVersion.document_id == document_id,
                )
                .with_for_update()
            )
            if document is None or version is None:
                raise DocumentNotFound
            if (
                document.status != DocumentLifecycle.ACTIVE.value
                or document.active_rag_version_id != version_id
                or version.file_status != FileStatus.STORED.value
            ):
                raise DocumentNotFound
            has_grant = self.session.scalar(
                select(DocumentGrant.id)
                .where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.revoked_at.is_(None),
                )
                .limit(1)
            )
            if has_grant is None:
                raise DocumentNotFound

            latest_success = self.session.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.version_id == version_id,
                    IngestionJob.status == IngestionStatus.SUCCEEDED.value,
                    IngestionJob.index_ref.is_not(None),
                )
                .order_by(desc(IngestionJob.completed_at), desc(IngestionJob.id))
                .with_for_update()
                .limit(1)
            )
            if latest_success is None:
                raise DocumentNotFound
            active_job = self.session.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.version_id == version_id,
                    IngestionJob.status.in_(
                        (IngestionStatus.PENDING.value, IngestionStatus.PROCESSING.value)
                    ),
                )
                .with_for_update()
                .limit(1)
            )
            if active_job is not None:
                raise DocumentConflict
            if latest_success.index_ref != expected_index_ref:
                return latest_success, True

            job = IngestionJob(
                id=uuid4(),
                version_id=version_id,
                idempotency_key=idempotency_key,
                status=IngestionStatus.PENDING.value,
                attempt_number=0,
                next_action_at=now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(job)
            self.session.flush()
        return job, False

    def get_ai_index_rebuild_job(
        self, *, version_id: UUID, job_id: UUID, recovery_key: UUID, expected_index_ref: str
    ) -> IngestionJob | None:
        return self.session.scalar(
            select(IngestionJob).where(
                IngestionJob.id == job_id,
                IngestionJob.version_id == version_id,
                IngestionJob.idempotency_key
                == self._ai_rebuild_key(recovery_key, expected_index_ref),
            )
        )

    def create_grant(
        self,
        *,
        document_id: UUID,
        owner_id: UUID,
        classroom_id: UUID,
        actor_id: UUID,
    ) -> tuple[DocumentGrant, bool]:
        with transaction(self.session):
            document = self.get_owned_document(document_id, owner_id, lock=True)
            if document is None:
                raise DocumentNotFound
            if document.status != DocumentLifecycle.ACTIVE.value:
                raise DocumentConflict
            existing = self.session.scalar(
                select(DocumentGrant)
                .where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.classroom_id == classroom_id,
                    DocumentGrant.revoked_at.is_(None),
                )
                .with_for_update()
            )
            if existing is not None:
                return existing, False
            grant = DocumentGrant(
                id=uuid4(),
                document_id=document_id,
                classroom_id=classroom_id,
                granted_by=actor_id,
            )
            self.session.add(grant)
            self.session.flush()
        return grant, True

    def revoke_grant(self, *, document_id: UUID, grant_id: UUID, actor_id: UUID) -> bool:
        now = datetime.now(UTC)
        with transaction(self.session):
            document = self.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            if document is None:
                raise DocumentNotFound
            if document.status != DocumentLifecycle.ACTIVE.value:
                return False
            grant = self.session.scalar(
                select(DocumentGrant)
                .where(
                    DocumentGrant.id == grant_id,
                    DocumentGrant.document_id == document_id,
                )
                .with_for_update()
            )
            if grant is None or grant.revoked_at is not None:
                return False
            grant.revoked_by = actor_id
            grant.revoked_at = now
        return True

    def request_deletion(self, document_id: UUID, owner_id: UUID, actor_id: UUID) -> None:
        now = datetime.now(UTC)
        with transaction(self.session):
            document = self.get_owned_document(document_id, owner_id, lock=True)
            if document is None:
                raise DocumentNotFound
            if document.status != DocumentLifecycle.ACTIVE.value:
                return
            document.status = DocumentLifecycle.DELETING.value
            document.deleted_at = now
            document.updated_at = now
            grants = self.session.scalars(
                select(DocumentGrant)
                .where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.revoked_at.is_(None),
                )
                .with_for_update()
            ).all()
            for grant in grants:
                grant.revoked_by = actor_id
                grant.revoked_at = now

    def active_grants(self, document_id: UUID) -> list[DocumentGrant]:
        return list(
            self.session.scalars(
                select(DocumentGrant).where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.revoked_at.is_(None),
                )
            ).all()
        )

    def active_class_grant(self, document_id: UUID, classroom_id: UUID) -> DocumentGrant | None:
        return self.session.scalar(
            select(DocumentGrant).where(
                DocumentGrant.document_id == document_id,
                DocumentGrant.classroom_id == classroom_id,
                DocumentGrant.revoked_at.is_(None),
            )
        )

    def rag_scope(self, classroom_id: UUID) -> list[tuple[Document, DocumentVersion, IngestionJob]]:
        statement = (
            select(Document, DocumentVersion)
            .join(DocumentGrant, DocumentGrant.document_id == Document.id)
            .join(DocumentVersion, DocumentVersion.id == Document.active_rag_version_id)
            .where(
                DocumentGrant.classroom_id == classroom_id,
                DocumentGrant.revoked_at.is_(None),
                Document.status == DocumentLifecycle.ACTIVE.value,
                DocumentVersion.file_status == FileStatus.STORED.value,
            )
            .order_by(Document.id, DocumentVersion.id)
        )
        active_versions = self.session.execute(statement).all()
        version_ids = [version.id for _, version in active_versions]
        if not version_ids:
            return []
        jobs = self.session.scalars(
            select(IngestionJob)
            .where(
                IngestionJob.version_id.in_(version_ids),
                IngestionJob.status == IngestionStatus.SUCCEEDED.value,
                IngestionJob.index_ref.is_not(None),
            )
            .order_by(desc(IngestionJob.completed_at), desc(IngestionJob.id))
        ).all()
        latest_success: dict[UUID, IngestionJob] = {}
        for job in jobs:
            latest_success.setdefault(job.version_id, job)
        return [
            (document, version, latest_success[version.id])
            for document, version in active_versions
            if version.id in latest_success
        ]

    def validate_rag_reference(
        self, classroom_id: UUID, document_id: UUID, version_id: UUID, index_ref: str
    ) -> bool:
        latest_success_id = (
            select(IngestionJob.id)
            .where(
                IngestionJob.version_id == DocumentVersion.id,
                IngestionJob.status == IngestionStatus.SUCCEEDED.value,
                IngestionJob.index_ref.is_not(None),
            )
            .order_by(desc(IngestionJob.completed_at), desc(IngestionJob.id))
            .limit(1)
            .correlate(DocumentVersion)
            .scalar_subquery()
        )
        return (
            self.session.scalar(
                select(Document.id)
                .join(DocumentGrant, DocumentGrant.document_id == Document.id)
                .join(
                    DocumentVersion,
                    and_(
                        DocumentVersion.id == version_id,
                        DocumentVersion.document_id == Document.id,
                    ),
                )
                .join(IngestionJob, IngestionJob.id == latest_success_id)
                .where(
                    Document.id == document_id,
                    Document.status == DocumentLifecycle.ACTIVE.value,
                    Document.active_rag_version_id == version_id,
                    DocumentGrant.classroom_id == classroom_id,
                    DocumentGrant.revoked_at.is_(None),
                    DocumentVersion.file_status == FileStatus.STORED.value,
                    IngestionJob.index_ref == index_ref,
                )
                .limit(1)
            )
            is not None
        )

    def _list_page(
        self,
        model: type[Any],
        conditions: tuple[Any, ...],
        *,
        cursor: str | None,
        limit: int,
        scope: str,
        timestamp_column=None,
    ) -> tuple[list[Any], str | None]:
        statement = select(model).where(*conditions)
        return self._list_statement_page(statement, model, cursor, limit, scope, timestamp_column)

    def _list_statement_page(
        self,
        statement,
        model: type[Any],
        cursor: str | None,
        limit: int,
        scope: str,
        timestamp_column=None,
    ) -> tuple[list[Any], str | None]:
        timestamp_column = timestamp_column if timestamp_column is not None else model.created_at
        id_column = model.id
        if cursor is not None:
            try:
                created_at, item_id = decode_document_cursor(cursor, scope=scope)
            except ValueError:
                from fastapi import HTTPException

                raise HTTPException(status_code=400, detail="INVALID_CURSOR") from None
            statement = statement.where(
                or_(
                    timestamp_column < created_at,
                    and_(timestamp_column == created_at, id_column < item_id),
                )
            )
        statement = statement.order_by(desc(timestamp_column), desc(id_column)).limit(limit + 1)
        rows = list(self.session.scalars(statement).all())
        has_more = len(rows) > limit
        items = rows[:limit]
        next_cursor = (
            encode_document_cursor(getattr(items[-1], timestamp_column.key), items[-1].id, scope)
            if has_more and items
            else None
        )
        return items, next_cursor

    @staticmethod
    def version_read(version: DocumentVersion) -> DocumentVersionRead:
        return DocumentVersionRead(
            id=version.id,
            document_id=version.document_id,
            version_number=version.version_number,
            original_filename=version.original_filename,
            mime_type=version.mime_type,
            size_bytes=version.size_bytes,
            file_status=FileStatus(version.file_status),
            created_at=version.created_at,
            stored_at=version.stored_at,
        )

    @staticmethod
    def grant_read(grant: DocumentGrant) -> GrantRead:
        return GrantRead(
            id=grant.id,
            document_id=grant.document_id,
            classroom_id=grant.classroom_id,
            granted_by=grant.granted_by,
            granted_at=grant.granted_at,
            revoked_at=grant.revoked_at,
        )

    @staticmethod
    def job_read(job: IngestionJob) -> IngestionJobRead:
        return IngestionJobRead(
            id=job.id,
            version_id=job.version_id,
            status=IngestionStatus(job.status),
            error_code=job.error_code,
            created_at=job.created_at,
            updated_at=job.updated_at,
            completed_at=job.completed_at,
        )

    @staticmethod
    def _version_summary(version: DocumentVersion | None) -> DocumentVersionSummary | None:
        if version is None:
            return None
        return DocumentVersionSummary(
            id=version.id,
            version_number=version.version_number,
            file_status=FileStatus(version.file_status),
        )
