import hashlib
import io
import logging
import os
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from anyio import from_thread
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from document_service.auth import require_document_user
from document_service.config import settings
from document_service.contracts.dto import (
    DocumentPage,
    DocumentPageQuery,
    DocumentPatchRequest,
    DocumentRead,
    DocumentVersionPage,
    DocumentVersionRead,
    GrantCreateRequest,
    GrantPage,
    GrantRead,
    IngestionJobPage,
    IngestionJobRead,
)
from document_service.core_authorization import (
    CoreAuthorizationClient,
    CoreAuthorizationError,
    DocumentAuthorizationAction,
)
from document_service.core_identity import CoreUserPrincipal
from document_service.db import get_db
from document_service.models import Document
from document_service.pagination import decode_document_cursor, encode_document_cursor
from document_service.repository import (
    DocumentConflict,
    DocumentNotFound,
    DocumentRepository,
)
from document_service.runtime import (
    get_core_authorization_client,
    get_storage_backend,
    get_upload_scanner,
)
from document_service.storage.interface import (
    ObjectNotFound,
    StorageBackend,
    StorageError,
)
from document_service.upload_policy import (
    InvalidUploadContent,
    InvalidUploadFilename,
    UnsupportedUploadFormat,
    UploadStreamNotRewindable,
    UploadTooLarge,
    inspect_upload_content,
)
from document_service.upload_security import MalwareDetected, MalwareScanner, UploadSecurityError

Lecturer = Annotated[CoreUserPrincipal, Depends(require_document_user)]
DatabaseSession = Annotated[Session, Depends(get_db)]
CoreAuthorization = Annotated[CoreAuthorizationClient, Depends(get_core_authorization_client)]
Storage = Annotated[StorageBackend, Depends(get_storage_backend)]
UploadScanner = Annotated[MalwareScanner, Depends(get_upload_scanner)]

router = APIRouter(prefix="/api/v1", tags=["Document"])
_LOGGER = logging.getLogger(__name__)


def _require_lecturer(actor: CoreUserPrincipal) -> None:
    if "LECTURER" not in actor.roles:
        raise HTTPException(status_code=403, detail="FORBIDDEN")


def _document_repository(session: Session) -> DocumentRepository:
    return DocumentRepository(session)


def _core_action(
    client: CoreAuthorizationClient,
    actor: CoreUserPrincipal,
    classroom_id: UUID,
    action: DocumentAuthorizationAction,
) -> bool:
    async def check() -> bool:
        return await client.check_class_action(
            user_id=actor.sub,
            classroom_id=classroom_id,
            action=action,
        )

    try:
        return from_thread.run(check)
    except CoreAuthorizationError as error:
        _LOGGER.warning("Core class authorization unavailable; error_type=%s", type(error).__name__)
        raise HTTPException(status_code=503, detail="AUTHORIZATION_UNAVAILABLE") from None


def _require_document_reader(
    repository: DocumentRepository,
    session: Session,
    document_id: UUID,
    actor: CoreUserPrincipal,
    core: CoreAuthorizationClient,
) -> tuple[Document, bool]:
    document = repository.get_document(document_id)
    if document is None or document.status == "DELETED":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    is_owner = document.owner_id == actor.sub
    if is_owner:
        return document, True
    if document.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    classroom_ids = [grant.classroom_id for grant in repository.active_grants(document.id)]
    session.rollback()
    for classroom_id in classroom_ids:
        if _core_action(core, actor, classroom_id, DocumentAuthorizationAction.DOCUMENT_READ):
            session.rollback()
            fresh_document = repository.get_document(document_id)
            fresh_grant = repository.active_class_grant(document_id, classroom_id)
            if (
                fresh_document is not None
                and fresh_document.status == "ACTIVE"
                and fresh_grant is not None
            ):
                return fresh_document, False
    raise HTTPException(status_code=404, detail="NOT_FOUND")


def _page_query(limit: int, cursor: str | None) -> DocumentPageQuery:
    try:
        return DocumentPageQuery.model_validate({"limit": limit, "cursor": cursor})
    except ValueError:
        raise HTTPException(status_code=422, detail="VALIDATION_ERROR") from None


def _map_repository_error(error: Exception) -> HTTPException:
    if isinstance(error, DocumentNotFound):
        return HTTPException(status_code=404, detail="NOT_FOUND")
    if isinstance(error, DocumentConflict):
        return HTTPException(status_code=409, detail="CONFLICT")
    return HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")


def _safe_content_disposition(filename: str) -> str:
    fallback = "".join(
        character if character.isascii() and character.isalnum() else "_" for character in filename
    )
    fallback = fallback.strip("_") or "download"
    encoded = quote(filename, safe="", encoding="utf-8", errors="strict")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


@router.post("/documents", response_model=DocumentRead, status_code=201)
def create_document(
    actor: Lecturer,
    session: DatabaseSession,
    storage: Storage,
    scanner: UploadScanner,
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str, Form(min_length=1)],
) -> DocumentRead:
    _require_lecturer(actor)
    cleaned_title = title.strip()
    if not cleaned_title:
        raise HTTPException(status_code=422, detail="VALIDATION_ERROR")
    persisted_document_id, _version_id, _job_id = _store_upload(
        session,
        storage,
        scanner,
        actor,
        file,
        title=cleaned_title,
        document_id=None,
    )
    repository = _document_repository(session)
    document = repository.get_document(persisted_document_id)
    if document is None:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")
    return repository.document_read(document)


@router.get("/documents", response_model=DocumentPage)
def list_documents(
    actor: Lecturer,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> DocumentPage:
    _require_lecturer(actor)
    return _document_repository(session).list_owned_documents(actor.sub, _page_query(limit, cursor))


@router.get("/documents/{id}", response_model=DocumentRead)
def get_document(
    id: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
) -> DocumentRead:
    repository = _document_repository(session)
    document, _is_owner = _require_document_reader(repository, session, id, actor, core)
    session.rollback()
    document = repository.get_document(id)
    if document is None or document.status == "DELETED":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return repository.document_read(document)


@router.patch("/documents/{id}", response_model=DocumentRead)
def update_document(
    id: UUID,
    body: DocumentPatchRequest,
    actor: Lecturer,
    session: DatabaseSession,
) -> DocumentRead:
    _require_lecturer(actor)
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="VALIDATION_ERROR")
    repository = _document_repository(session)
    try:
        repository.update_title(id, actor.sub, title)
    except (DocumentNotFound, DocumentConflict) as error:
        raise _map_repository_error(error) from None
    return repository.document_read(repository.get_owned_document(id, actor.sub))


@router.delete("/documents/{id}", status_code=202)
def request_document_deletion(
    id: UUID,
    actor: Lecturer,
    session: DatabaseSession,
) -> Response:
    _require_lecturer(actor)
    try:
        _document_repository(session).request_deletion(id, actor.sub, actor.sub)
    except DocumentNotFound as error:
        raise _map_repository_error(error) from None
    return Response(status_code=202)


@router.post("/documents/{id}/versions", response_model=DocumentVersionRead, status_code=201)
def upload_document_version(
    id: UUID,
    actor: Lecturer,
    session: DatabaseSession,
    storage: Storage,
    scanner: UploadScanner,
    file: Annotated[UploadFile, File(...)],
) -> DocumentVersionRead:
    _require_lecturer(actor)
    _persisted_document_id, version_id, _job_id = _store_upload(
        session,
        storage,
        scanner,
        actor,
        file,
        title=None,
        document_id=id,
    )
    repository = _document_repository(session)
    version = repository.get_version(id, version_id)
    if version is None:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")
    return repository.version_read(version)


@router.get("/documents/{id}/versions", response_model=DocumentVersionPage)
def list_document_versions(
    id: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> DocumentVersionPage:
    repository = _document_repository(session)
    _require_document_reader(repository, session, id, actor, core)
    session.rollback()
    return repository.list_versions(id, _page_query(limit, cursor))


@router.get("/documents/{id}/versions/{vid}", response_model=DocumentVersionRead)
def get_document_version(
    id: UUID,
    vid: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
) -> DocumentVersionRead:
    repository = _document_repository(session)
    document, is_owner = _require_document_reader(repository, session, id, actor, core)
    session.rollback()
    if document.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    version = repository.get_version(id, vid)
    if version is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    if not is_owner and document.active_rag_version_id != vid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return repository.version_read(version)


@router.get("/documents/{id}/versions/{vid}/download")
def download_document_version(
    id: UUID,
    vid: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
    storage: Storage,
) -> StreamingResponse:
    repository = _document_repository(session)
    document, is_owner = _require_document_reader(repository, session, id, actor, core)
    session.rollback()
    version = repository.get_version(id, vid)
    if version is None or version.file_status != "STORED" or not version.storage_key:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    if not is_owner and document.active_rag_version_id != vid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    storage_key = version.storage_key
    size_bytes = version.size_bytes
    sha256 = version.sha256
    mime_type = version.mime_type
    filename = version.original_filename
    session.rollback()
    if size_bytes is None or sha256 is None or mime_type is None:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")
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
            "Content-Disposition": _safe_content_disposition(filename or "download"),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


_OFFICE_PREVIEW_EXTS: dict[str, str] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "text/plain": ".txt",
    "text/markdown": ".txt",
}


def _open_office_preview_pdf(
    storage: Storage,
    storage_key: str,
    doc_id: UUID,
    vid: UUID,
    mime_type: str,
):
    preview_key = f"previews/{doc_id}/{vid}.pdf"
    try:
        cached = storage.open_read(preview_key)
        try:
            pdf_bytes = cached.read()
        finally:
            cached.close()
        return io.BytesIO(pdf_bytes), len(pdf_bytes), hashlib.sha256(pdf_bytes).hexdigest()
    except ObjectNotFound:
        pass
    except StorageError:
        pass

    ext = _OFFICE_PREVIEW_EXTS[mime_type]
    try:
        src_stream = storage.open_read(storage_key)
    except (ObjectNotFound, StorageError):
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None

    with tempfile.TemporaryDirectory(prefix="lumi-preview-") as tmpdir:
        tmp_path = Path(tmpdir)
        input_path = tmp_path / f"source{ext}"
        try:
            with input_path.open("wb") as out_fp:
                while chunk := src_stream.read(64 * 1024):
                    out_fp.write(chunk)
        finally:
            src_stream.close()

        env = {**os.environ, "HOME": tmpdir}
        try:
            subprocess.run(
                [
                    "soffice",
                    "--headless",
                    "--nologo",
                    "--nofirststartwizard",
                    "--norestore",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    tmpdir,
                    str(input_path),
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=45,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=415, detail="PREVIEW_FORMAT_UNSUPPORTED") from None
        except (subprocess.SubprocessError, OSError):
            raise HTTPException(status_code=503, detail="PREVIEW_CONVERSION_FAILED") from None

        pdf_path = tmp_path / "source.pdf"
        if not pdf_path.is_file():
            raise HTTPException(status_code=503, detail="PREVIEW_CONVERSION_FAILED")
        pdf_bytes = pdf_path.read_bytes()

    try:
        storage.write(preview_key, io.BytesIO(pdf_bytes))
    except StorageError:
        logger.warning("Failed to cache converted preview PDF for %s/%s", doc_id, vid)

    return io.BytesIO(pdf_bytes), len(pdf_bytes), hashlib.sha256(pdf_bytes).hexdigest()


@router.get("/classrooms/{cid}/documents/{id}/versions/{vid}/preview")
def preview_classroom_document_version(
    cid: UUID,
    id: UUID,
    vid: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
    storage: Storage,
) -> StreamingResponse:
    repository = _document_repository(session)
    document = repository.get_document(id)
    grant = repository.active_class_grant(id, cid)
    if (
        document is None
        or document.status != "ACTIVE"
        or document.active_rag_version_id != vid
        or grant is None
    ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    session.rollback()
    if not _core_action(core, actor, cid, DocumentAuthorizationAction.DOCUMENT_READ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")

    session.rollback()
    document = repository.get_document(id)
    grant = repository.active_class_grant(id, cid)
    version = repository.get_version(id, vid)
    if (
        document is None
        or document.status != "ACTIVE"
        or document.active_rag_version_id != vid
        or grant is None
        or version is None
        or version.file_status != "STORED"
        or not version.storage_key
    ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    if version.mime_type != "application/pdf" and version.mime_type not in _OFFICE_PREVIEW_EXTS:
        raise HTTPException(status_code=415, detail="PREVIEW_FORMAT_UNSUPPORTED")

    storage_key = version.storage_key
    mime_type = version.mime_type
    size_bytes = version.size_bytes
    sha256 = version.sha256
    raw_name = version.original_filename or "document.pdf"
    filename = raw_name if mime_type == "application/pdf" else f"{Path(raw_name).stem}.pdf"
    session.rollback()
    if size_bytes is None or sha256 is None:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE")
    if mime_type == "application/pdf":
        try:
            stream = storage.open_read(storage_key)
        except (ObjectNotFound, StorageError):
            raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None
    else:
        stream, size_bytes, sha256 = _open_office_preview_pdf(
            storage, storage_key, id, vid, mime_type
        )

    def chunks() -> Iterator[bytes]:
        try:
            while block := stream.read(64 * 1024):
                yield block
        finally:
            stream.close()

    return StreamingResponse(
        chunks(),
        media_type="application/pdf",
        headers={
            "Content-Length": str(size_bytes),
            "X-Content-SHA256": sha256,
            "X-Document-ID": str(id),
            "X-Document-Version-ID": str(vid),
            "Content-Disposition": (
                "inline; filename*=UTF-8''"
                f"{quote(filename, safe='', encoding='utf-8', errors='strict')}"
            ),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/documents/{id}/grants", response_model=GrantRead)
def create_document_grant(
    id: UUID,
    body: GrantCreateRequest,
    actor: Lecturer,
    session: DatabaseSession,
    core: CoreAuthorization,
) -> Response:
    _require_lecturer(actor)
    if not _core_action(core, actor, body.classroom_id, DocumentAuthorizationAction.DOCUMENT_SHARE):
        raise HTTPException(status_code=403, detail="FORBIDDEN")
    try:
        grant, created = _document_repository(session).create_grant(
            document_id=id,
            owner_id=actor.sub,
            classroom_id=body.classroom_id,
            actor_id=actor.sub,
        )
    except (DocumentNotFound, DocumentConflict) as error:
        raise _map_repository_error(error) from None
    repository = _document_repository(session)
    return Response(
        content=repository.grant_read(grant).model_dump_json(),
        status_code=201 if created else 200,
        media_type="application/json",
    )


@router.get("/documents/{id}/grants", response_model=GrantPage)
def list_document_grants(
    id: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> GrantPage:
    _require_lecturer(actor)
    repository = _document_repository(session)
    document = repository.get_document(id)
    if document is None or document.status == "DELETED":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    if document.owner_id == actor.sub:
        session.rollback()
        return repository.list_grants(id, _page_query(limit, cursor))
    if document.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    grants = [repository.grant_read(grant) for grant in repository.active_grants(id)]
    session.rollback()
    visible = [
        grant
        for grant in grants
        if _core_action(core, actor, grant.classroom_id, DocumentAuthorizationAction.DOCUMENT_SHARE)
    ]
    if not visible:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    scope = f"grants:{id}:reader:{actor.sub}"
    if cursor is not None:
        try:
            cursor_time, cursor_id = decode_document_cursor(cursor, scope=scope)
        except ValueError:
            raise HTTPException(status_code=400, detail="INVALID_CURSOR") from None
        visible = [
            grant
            for grant in visible
            if grant.granted_at < cursor_time
            or (grant.granted_at == cursor_time and grant.id < cursor_id)
        ]
    visible.sort(key=lambda grant: (grant.granted_at, grant.id), reverse=True)
    has_more = len(visible) > limit
    items = visible[:limit]
    next_cursor = (
        encode_document_cursor(items[-1].granted_at, items[-1].id, scope)
        if has_more and items
        else None
    )
    return GrantPage(items=items, next_cursor=next_cursor)


@router.delete("/documents/{id}/grants/{gid}", status_code=204)
def revoke_document_grant(
    id: UUID,
    gid: UUID,
    actor: Lecturer,
    session: DatabaseSession,
    core: CoreAuthorization,
) -> Response:
    _require_lecturer(actor)
    repository = _document_repository(session)
    document = repository.get_document(id)
    grant = repository.get_grant(id, gid)
    if document is None or grant is None or document.status == "DELETED":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    if grant.revoked_at is not None:
        return Response(status_code=204)
    if document.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    classroom_id = grant.classroom_id
    session.rollback()
    if not _core_action(core, actor, classroom_id, DocumentAuthorizationAction.DOCUMENT_SHARE):
        raise HTTPException(status_code=403, detail="FORBIDDEN")
    try:
        repository.revoke_grant(
            document_id=id,
            grant_id=gid,
            actor_id=actor.sub,
        )
    except DocumentNotFound as error:
        raise _map_repository_error(error) from None
    return Response(status_code=204)


@router.get("/classrooms/{cid}/documents", response_model=DocumentPage)
def list_classroom_documents(
    cid: UUID,
    actor: Annotated[CoreUserPrincipal, Depends(require_document_user)],
    session: DatabaseSession,
    core: CoreAuthorization,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> DocumentPage:
    if not _core_action(core, actor, cid, DocumentAuthorizationAction.DOCUMENT_READ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return _document_repository(session).list_classroom_documents(cid, _page_query(limit, cursor))


@router.get("/documents/{id}/versions/{vid}/jobs", response_model=IngestionJobPage)
def list_version_jobs(
    id: UUID,
    vid: UUID,
    actor: Lecturer,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> IngestionJobPage:
    _require_lecturer(actor)
    repository = _document_repository(session)
    if (
        repository.get_owned_document(id, actor.sub) is None
        or repository.get_version(id, vid) is None
    ):
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    session.rollback()
    return repository.list_jobs(vid, _page_query(limit, cursor))


@router.post(
    "/documents/{id}/versions/{vid}/jobs",
    response_model=IngestionJobRead,
    status_code=202,
)
def retry_version_ingestion(
    id: UUID,
    vid: UUID,
    actor: Lecturer,
    session: DatabaseSession,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
) -> IngestionJobRead:
    _require_lecturer(actor)
    try:
        job = _document_repository(session).retry_ingestion(
            id,
            vid,
            idempotency_key=idempotency_key,
        )
    except (DocumentNotFound, DocumentConflict) as error:
        raise _map_repository_error(error) from None
    return _document_repository(session).job_read(job)


@router.get("/documents/{id}/versions/{vid}/jobs/{jid}", response_model=IngestionJobRead)
def get_ingestion_job(
    id: UUID,
    vid: UUID,
    jid: UUID,
    actor: Lecturer,
    session: DatabaseSession,
) -> IngestionJobRead:
    _require_lecturer(actor)
    job = _document_repository(session).get_job(id, vid, jid)
    if job is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return _document_repository(session).job_read(job)


def _store_upload(
    session: Session,
    storage: StorageBackend,
    scanner: MalwareScanner,
    actor: CoreUserPrincipal,
    upload: UploadFile,
    *,
    title: str | None,
    document_id: UUID | None,
) -> tuple[UUID, UUID, UUID]:
    filename = upload.filename or ""
    try:
        inspection = inspect_upload_content(
            filename,
            upload.file,
            maximum_size_bytes=settings.max_upload_size_bytes,
            max_ooxml_entries=settings.max_ooxml_entries,
            max_ooxml_uncompressed_bytes=settings.max_ooxml_uncompressed_bytes,
            max_ooxml_entry_bytes=settings.max_ooxml_entry_bytes,
            max_ooxml_compression_ratio=settings.max_ooxml_compression_ratio,
        )
    except InvalidUploadFilename:
        raise HTTPException(status_code=422, detail="VALIDATION_ERROR") from None
    except UnsupportedUploadFormat:
        raise HTTPException(status_code=415, detail="UNSUPPORTED_MEDIA_TYPE") from None
    except UploadTooLarge:
        raise HTTPException(status_code=413, detail="PAYLOAD_TOO_LARGE") from None
    except (InvalidUploadContent, UploadStreamNotRewindable):
        raise HTTPException(status_code=415, detail="UNSUPPORTED_MEDIA_TYPE") from None

    async def scan() -> None:
        await scanner.scan(
            upload.file,
            filename=filename,
            mime_type=inspection.mime_type,
        )

    try:
        from_thread.run(scan)
        upload.file.seek(0)
    except MalwareDetected:
        raise HTTPException(status_code=422, detail="VALIDATION_ERROR") from None
    except UploadSecurityError:
        raise HTTPException(status_code=503, detail="UPLOAD_SECURITY_UNAVAILABLE") from None
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="UPLOAD_SECURITY_UNAVAILABLE") from None

    version_id = uuid4()
    storage_key = f"v1/{actor.sub}/{version_id}"
    repository = _document_repository(session)
    try:
        persisted_document_id, _version_number = repository.begin_upload(
            owner_id=actor.sub,
            title=title,
            document_id=document_id,
            version_id=version_id,
            storage_key=storage_key,
            original_filename=filename,
            mime_type=inspection.mime_type,
        )
    except (DocumentNotFound, DocumentConflict) as error:
        raise _map_repository_error(error) from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE") from None

    try:
        job_id, _stored = repository.publish_upload(
            document_id=persisted_document_id,
            version_id=version_id,
            persist_object=lambda key: storage.write(key, upload.file),
        )
    except (DocumentNotFound, DocumentConflict) as error:
        try:
            repository.fail_upload(document_id=persisted_document_id, version_id=version_id)
        except SQLAlchemyError:
            pass
        raise _map_repository_error(error) from None
    except StorageError:
        try:
            repository.fail_upload(document_id=persisted_document_id, version_id=version_id)
        except SQLAlchemyError:
            pass
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None
    except SQLAlchemyError:
        # Commit outcome is uncertain; never remove an object that may now have a row/job.
        raise HTTPException(status_code=503, detail="DOCUMENT_UNAVAILABLE") from None
    return persisted_document_id, version_id, job_id
