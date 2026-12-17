from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Request, UploadFile

from app.common.auth import Lecturer
from app.common.config import Config
from app.common.db import Db
from app.common.errors import correlation_id
from app.common.storage import Storage
from app.common.upload_security import create_upload_scanner
from app.modules.library.public import require_owned_document
from app.modules.versions.schemas import (
    ApproveBlocksRequest,
    DocumentVersionDTO,
    TutorCoverageDTO,
    VersionActionRequest,
)
from app.modules.versions.service import (
    accept_version,
    approve_version_blocks,
    get_version_preview,
    get_version_tutor_coverage,
    retry_version,
    upload_version,
)

router = APIRouter(prefix="/api/v1/documents/{document_id}/versions", tags=["Versions"])


@router.post("", status_code=201)
def create_version(
    request: Request,
    document_id: UUID,
    actor: Lecturer,
    session: Db,
    storage: Storage,
    config: Config,
    request_id: Annotated[UUID, Depends(correlation_id)],
    file: Annotated[UploadFile, File()],
) -> DocumentVersionDTO:
    require_owned_document(session, document_id, actor)
    scanner = request.app.state.upload_scanner or create_upload_scanner(config)
    return upload_version(
        session, storage, config, actor, document_id, file, request_id, scanner
    )


@router.post("/{version_id}/accept")
def accept(
    document_id: UUID,
    version_id: UUID,
    actor: Lecturer,
    session: Db,
    storage: Storage,
    request_id: Annotated[UUID, Depends(correlation_id)],
    body: VersionActionRequest | None = None,
) -> DocumentVersionDTO:
    return accept_version(
        session,
        storage,
        actor,
        document_id,
        version_id,
        request_id,
        approve_held_blocks=body.approve_held_blocks if body is not None else False,
        approved_block_ids=body.approved_block_ids if body is not None else None,
    )


@router.get("/{version_id}/preview")
def preview_version(
    document_id: UUID,
    version_id: UUID,
    actor: Lecturer,
    session: Db,
    storage: Storage,
) -> dict:
    return get_version_preview(session, storage, actor, document_id, version_id)


@router.get("/{version_id}/tutor-coverage")
def tutor_coverage(
    document_id: UUID,
    version_id: UUID,
    actor: Lecturer,
    session: Db,
    storage: Storage,
) -> TutorCoverageDTO:
    return get_version_tutor_coverage(session, storage, actor, document_id, version_id)


@router.post("/{version_id}/approve-blocks")
def approve_blocks(
    document_id: UUID,
    version_id: UUID,
    actor: Lecturer,
    session: Db,
    storage: Storage,
    request_id: Annotated[UUID, Depends(correlation_id)],
    body: ApproveBlocksRequest,
) -> DocumentVersionDTO:
    return approve_version_blocks(
        session,
        storage,
        actor,
        document_id,
        version_id,
        request_id,
        approve_held_blocks=body.approve_held_blocks,
        approved_block_ids=body.approved_block_ids,
    )


@router.post("/{version_id}/retry")
def retry(
    document_id: UUID,
    version_id: UUID,
    actor: Lecturer,
    session: Db,
    request_id: Annotated[UUID, Depends(correlation_id)],
    _body: VersionActionRequest | None = None,
) -> DocumentVersionDTO:
    return retry_version(session, actor, document_id, version_id, request_id)
