from __future__ import annotations

import shutil
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from rag.indexing.canonical_text import canonical_to_markdown
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import chunking_is_current

from app.common.db import Database
from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, DocumentPort
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import publish_generation, record_failed_build
from app.runtime.rag_runtime import RagRuntime


async def build_and_publish_version(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    *,
    document_id: UUID,
    document_version_id: UUID,
    correlation_id: str,
) -> str:
    """Fetch Canonical artifact, build versioned embedding corpus, and publish READY pointer."""
    runtime.evict_canonical_records(document_version_id)
    if not runtime.has_embedding_config():
        return "skipped_unconfigured"
    if not hasattr(document, "canonical_artifact"):
        return "skipped_unconfigured"

    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=document_version_id,
        source_id=str(document_version_id),
    )
    artifact = await document.canonical_artifact(grant, correlation_id)
    if artifact is None:
        raise AppError(404)

    full_text, _ = canonical_to_markdown(artifact)
    if not full_text.strip():
        return "skipped_empty"

    source_id = str(document_version_id)
    source_sha256 = sha256(full_text.encode("utf-8")).hexdigest()
    root = runtime.settings.ai_index_root
    if root is None:
        return "skipped_unconfigured"

    def build_and_commit() -> str:
        with database.SessionLocal() as session:
            existing = session.get(IndexedDocumentVersion, document_version_id)
            # A corpus from an older chunker no longer loads; rebuild it from the
            # same source instead of reporting it ready.
            if (
                existing is not None
                and existing.status == IndexStatus.READY
                and existing.source_sha256 == source_sha256
                and existing.artifact_path is not None
                and chunking_is_current(existing.artifact_path)
            ):
                return "already_ready"
            expected_gen_id = (
                existing.corpus_generation_id
                if existing is not None and existing.status == IndexStatus.READY
                else None
            )

        encoder = runtime.encoder()
        resolved_root = Path(root).resolve(strict=True)
        generation_id = uuid4()
        target_dir = resolved_root / str(generation_id)
        try:
            build_corpus(
                [TextDocument(source_id=source_id, text=full_text, format="markdown")],
                target_dir,
                encoder=encoder,
            )
            with database.SessionLocal.begin() as session:
                publish_generation(
                    session,
                    artifact_root=resolved_root,
                    document_version_id=document_version_id,
                    generation_id=generation_id,
                    source_id=source_id,
                    source_sha256=source_sha256,
                    expected_generation_id=expected_gen_id,
                    encoder=encoder,
                )
        except AppError:
            shutil.rmtree(target_dir, ignore_errors=True)
            with database.SessionLocal.begin() as session:
                record_failed_build(session, document_version_id, source_sha256)
            raise
        except (OSError, ValueError, RuntimeError):
            shutil.rmtree(target_dir, ignore_errors=True)
            with database.SessionLocal.begin() as session:
                record_failed_build(session, document_version_id, source_sha256)
            raise AppError(503) from None

        if expected_gen_id is not None and expected_gen_id != generation_id:
            runtime.evict_retriever(expected_gen_id)
        return "published"

    return await runtime.executor.run(build_and_commit)
