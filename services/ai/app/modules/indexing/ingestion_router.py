from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.common.api import ERROR_RESPONSES, ApiServices
from app.common.auth import require_service_callers
from app.common.errors import AppError
from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus

router = APIRouter(prefix="/internal/v1", tags=["Document ingestion"], responses=ERROR_RESPONSES)
DocumentSubmit = Depends(require_service_callers("ai:ingestion:submit", {"document"}))
DocumentStatus = Depends(require_service_callers("ai:ingestion:status", {"document"}))


class IngestionSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    file_url: StrictStr = Field(min_length=1, max_length=2048)
    file_headers: dict[StrictStr, StrictStr]


class IngestionReceipt(BaseModel):
    job_id: str
    local_job_id: UUID
    document_id: UUID
    version_id: UUID
    status: IngestionJobStatus
    index_ref: str | None = None
    index_ready: bool = False
    error_code: str | None = None


def _validated_file_reference(payload: IngestionSubmit, settings) -> tuple[str, dict[str, str]]:
    if settings.document_api_url is None:
        raise AppError(503)
    try:
        configured = urlsplit(str(settings.document_api_url))
        file_url = urlsplit(payload.file_url)
    except ValueError:
        raise AppError(422) from None
    expected_path = f"/internal/v1/versions/{payload.version_id}/file"
    if (
        file_url.scheme != configured.scheme
        or file_url.netloc != configured.netloc
        or file_url.username
        or file_url.password
        or file_url.path != expected_path
        or file_url.query
        or file_url.fragment
    ):
        raise AppError(422)
    expected_headers = {"X-Ingestion-Job-ID": str(payload.local_job_id)}
    if payload.file_headers != expected_headers:
        raise AppError(422)
    return payload.file_url, expected_headers


def _same_request(row: IngestionJob, payload: IngestionSubmit, key: str, file_url: str) -> bool:
    return (
        row.local_job_id == payload.local_job_id
        and row.document_id == payload.document_id
        and row.version_id == payload.version_id
        and row.idempotency_key == key
        and row.file_url == file_url
        and row.file_headers == payload.file_headers
    )


@router.post(
    "/ingestion-jobs",
    status_code=202,
    response_model=IngestionReceipt,
    dependencies=[DocumentSubmit],
)
def submit_ingestion(
    payload: IngestionSubmit,
    api: ApiServices,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> IngestionReceipt:
    if idempotency_key is None or len(idempotency_key) > 200:
        raise AppError(422)
    try:
        key_uuid = UUID(idempotency_key)
    except ValueError:
        raise AppError(422) from None
    if key_uuid != payload.local_job_id:
        raise AppError(422)
    file_url, file_headers = _validated_file_reference(payload, api.runtime.settings)
    database = api.require_db()

    def persist() -> IngestionJob:
        try:
            with database.SessionLocal.begin() as session:
                existing = session.scalar(
                    select(IngestionJob)
                    .where(
                        or_(
                            IngestionJob.idempotency_key == idempotency_key,
                            IngestionJob.local_job_id == payload.local_job_id,
                        )
                    )
                    .with_for_update()
                )
                if existing is not None:
                    if not _same_request(existing, payload, idempotency_key, file_url):
                        raise AppError(409)
                    session.expunge(existing)
                    return existing
                row = IngestionJob(
                    local_job_id=payload.local_job_id,
                    document_id=payload.document_id,
                    version_id=payload.version_id,
                    idempotency_key=idempotency_key,
                    file_url=file_url,
                    file_headers=file_headers,
                    status=IngestionJobStatus.ACCEPTED,
                )
                session.add(row)
                session.flush()
                session.expunge(row)
                return row
        except IntegrityError:
            with database.SessionLocal() as session:
                existing = session.scalar(
                    select(IngestionJob).where(
                        or_(
                            IngestionJob.idempotency_key == idempotency_key,
                            IngestionJob.local_job_id == payload.local_job_id,
                        )
                    )
                )
                if existing is None or not _same_request(existing, payload, idempotency_key, file_url):
                    raise AppError(409) from None
                return existing

    row = persist()
    return _receipt(row)


@router.get(
    "/ingestion-jobs/{job_id}",
    response_model=IngestionReceipt,
    dependencies=[DocumentStatus],
)
def get_ingestion_status(
    job_id: str,
    api: ApiServices,
    local_job_id: Annotated[UUID, Query()],
) -> IngestionReceipt:
    try:
        remote_id = UUID(job_id)
    except ValueError:
        raise AppError(404) from None
    with api.require_db().SessionLocal() as session:
        row = session.scalar(
            select(IngestionJob).where(
                IngestionJob.id == remote_id,
                IngestionJob.local_job_id == local_job_id,
            )
        )
        if row is None:
            raise AppError(404)
        return _receipt(row)


def _receipt(row: IngestionJob) -> IngestionReceipt:
    return IngestionReceipt(
        job_id=str(row.id),
        local_job_id=row.local_job_id,
        document_id=row.document_id,
        version_id=row.version_id,
        status=row.status,
        index_ref=row.index_ref,
        index_ready=row.status == IngestionJobStatus.SUCCEEDED and row.index_ref is not None,
        error_code=row.error_code,
    )
