from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from lumi_service_auth import ServicePrincipal
from sqlalchemy.orm import Session

from document_service.auth import DocumentAiScope, require_document_ai_scope
from document_service.contracts.dto import (
    ClassroomRagScopeResponse,
    RagScopeDocumentRef,
    RagScopeValidationRequest,
    RagScopeValidationResponse,
)
from document_service.db import get_db
from document_service.models import Document, DocumentVersion, IngestionJob
from document_service.repository import DocumentRepository
from document_service.runtime import get_storage_backend
from document_service.storage.interface import ObjectNotFound, StorageBackend, StorageError

FileReader = Annotated[
    ServicePrincipal,
    Depends(require_document_ai_scope(DocumentAiScope.FILE_READ)),
]
RagScopeReader = Annotated[
    ServicePrincipal,
    Depends(require_document_ai_scope(DocumentAiScope.RAG_SCOPE_READ)),
]
RagScopeValidator = Annotated[
    ServicePrincipal,
    Depends(require_document_ai_scope(DocumentAiScope.RAG_SCOPE_VALIDATE)),
]
DatabaseSession = Annotated[Session, Depends(get_db)]
Storage = Annotated[StorageBackend, Depends(get_storage_backend)]

router = APIRouter(prefix="/internal/v1", tags=["Internal Document"])


@router.get("/versions/{version_id}/file")
def stream_ingestion_file(
    version_id: UUID,
    _caller: FileReader,
    session: DatabaseSession,
    storage: Storage,
    ingestion_job_id: Annotated[UUID, Header(alias="X-Ingestion-Job-ID")],
) -> StreamingResponse:
    version = session.get(DocumentVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    job = session.get(IngestionJob, ingestion_job_id)
    if (
        job is None
        or job.version_id != version.id
        or job.status != "PROCESSING"
        or not version.storage_key
        or version.file_status != "STORED"
    ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    document = session.get(Document, version.document_id)
    if document is None or document.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    storage_key = version.storage_key
    size_bytes = version.size_bytes
    mime_type = version.mime_type
    sha256 = version.sha256
    if size_bytes is None or mime_type is None or sha256 is None:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")
    session.rollback()
    try:
        stream = storage.open_read(storage_key)
    except ObjectNotFound:
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None
    except StorageError:
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None

    def chunks() -> Iterator[bytes]:
        try:
            while block := stream.read(64 * 1024):
                yield block
        finally:
            stream.close()

    return StreamingResponse(
        chunks(),
        media_type=mime_type,
        headers={
            "Content-Length": str(size_bytes),
            "X-Content-SHA256": sha256,
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/classrooms/{classroom_id}/rag-scope",
    response_model=ClassroomRagScopeResponse,
)
def get_classroom_rag_scope(
    classroom_id: UUID,
    _caller: RagScopeReader,
    session: DatabaseSession,
) -> ClassroomRagScopeResponse:
    repository = DocumentRepository(session)
    rows = repository.rag_scope(classroom_id)
    return ClassroomRagScopeResponse(
        classroom_id=classroom_id,
        documents=[
            RagScopeDocumentRef(
                document_id=document.id,
                version_id=version.id,
                index_ref=job.index_ref,
            )
            for document, version, job in rows
            if job.index_ref
        ],
    )


@router.post(
    "/rag-scope/validate",
    response_model=RagScopeValidationResponse,
)
def validate_rag_scope(
    body: RagScopeValidationRequest,
    _caller: RagScopeValidator,
    session: DatabaseSession,
) -> RagScopeValidationResponse:
    repository = DocumentRepository(session)
    invalid = [
        reference
        for reference in body.documents
        if not repository.validate_rag_reference(
            body.classroom_id,
            reference.document_id,
            reference.version_id,
            reference.index_ref,
        )
    ]
    return RagScopeValidationResponse(valid=not invalid, invalid_documents=invalid)
