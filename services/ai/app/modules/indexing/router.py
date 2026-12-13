from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from app.common.api import ERROR_RESPONSES, ApiServices
from app.common.auth import verify_internal_service_key
from app.common.errors import AppError
from app.common.logging import error_fields, logger
from app.integrations.document_client import SourceID
from app.modules.indexing.builder import request_index_build, retry_next_index
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.indexing.service import (
    invalidate_grants,
    mark_version_deleted,
    publish_generation,
    record_failed_build,
)

router = APIRouter(
    prefix="/internal/v1/document-versions/{document_version_id}",
    tags=["Indexing"],
    dependencies=[Depends(verify_internal_service_key)],
    responses=ERROR_RESPONSES,
)
Digest = Annotated[str, Field(strict=True, pattern=r"^[a-f0-9]{64}$")]


class IndexBuild(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_sha256: Digest


class IndexBuildTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    canonical_sha256: Digest | None = None


class IndexPublication(IndexBuild):
    source_id: SourceID
    generation_id: UUID
    expected_generation_id: UUID | None = None


async def _build_inline(api: ApiServices) -> None:
    try:
        await retry_next_index(
            api.require_db(),
            api.runtime,
            api.document,
            api.correlation_id,
            load_reranker=False,
        )
    except AppError as exc:
        # The row keeps its request and lease; it is built again on a later trigger.
        logger.warning("index_build_inline_failed", extra=error_fields(exc))


@router.post("/index/build", status_code=202)
async def build_index(
    document_version_id: UUID,
    body: IndexBuildTrigger,
    background: BackgroundTasks,
    api: ApiServices,
) -> Response:
    """Queue the build and answer 202; ai-worker builds and publishes the index."""
    outcome = await request_index_build(
        api.require_db(),
        api.runtime,
        document_id=body.document_id,
        document_version_id=document_version_id,
        canonical_sha256=body.canonical_sha256,
    )
    if outcome == "queued" and api.runtime.settings.ai_inline_quiz_execution:
        # No ai-worker in this deployment (as for quiz jobs): build after the response.
        background.add_task(_build_inline, api)
    return Response(status_code=202, headers={"X-Index-Build-Status": outcome})


@router.put("/index", status_code=204)
async def publish(document_version_id: UUID, body: IndexPublication, api: ApiServices) -> Response:
    db = api.require_db()
    root = api.runtime.settings.ai_index_root
    if root is None:
        raise AppError(503)

    def persist() -> tuple[object, UUID | None]:
        with api.runtime.hold_models():
            with db.SessionLocal.begin() as session:
                existing = session.get(IndexedDocumentVersion, document_version_id)
                previous_gen_id = (
                    existing.corpus_generation_id
                    if existing is not None
                    else body.expected_generation_id
                )
                loaded = publish_generation(
                    session,
                    artifact_root=root,
                    document_version_id=document_version_id,
                    generation_id=body.generation_id,
                    expected_generation_id=body.expected_generation_id,
                    source_id=body.source_id,
                    source_sha256=body.source_sha256,
                    encoder=api.runtime.encoder(),
                    reranker=api.runtime.try_reranker(),
                )
            return loaded, previous_gen_id

    loaded, previous_gen_id = await api.runtime.background_executor.run(persist)
    api.runtime.evict_canonical_records(document_version_id)
    api.runtime.clear_index_needs_rebuild(document_version_id)
    if previous_gen_id is not None and previous_gen_id != body.generation_id:
        api.runtime.evict_retriever(previous_gen_id)
    api.runtime.store_retriever(body.generation_id, loaded)
    return Response(status_code=204)


@router.post("/index/failure", status_code=204)
def record_failure(document_version_id: UUID, body: IndexBuild, api: ApiServices) -> Response:
    with api.require_db().SessionLocal.begin() as session:
        record_failed_build(session, document_version_id, body.source_sha256)
    return Response(status_code=204)


@router.post("/index/delete", status_code=204)
def delete_index(document_version_id: UUID, api: ApiServices) -> Response:
    """Idempotently mark indexing runs deleted and evict caches on document.deleted."""
    with api.require_db().SessionLocal.begin() as session:
        mark_version_deleted(session, api.runtime, document_version_id)
    return Response(status_code=204)


@router.post("/grant-invalidation", status_code=204)
def grant_invalidation(document_version_id: UUID, api: ApiServices) -> Response:
    with api.require_db().SessionLocal() as session:
        invalidate_grants(session, api.runtime, document_version_id)
    return Response(status_code=204)
