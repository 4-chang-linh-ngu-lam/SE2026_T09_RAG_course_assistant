"""Compose the corpus builder with lease fencing, S3 artifacts, and Qdrant upload."""

from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes
from ..contracts.indexing import IndexingKey, build_indexing_identity
from ..embedding.bge_embedding import compute_canary_vectors
from ..ingestion.leases import LeaseHeartbeat, default_worker_id
from ..worker.isolation import run_isolated
from ..worker.spans import trace_span
from .artifact_store import ArtifactReference, S3CorpusStore
from .rag_corpus import TextDocument, build_corpus

logger = logging.getLogger("services.rag.indexing")


def _identity(
    document: TextDocument,
    encoder,
    max_tokens: int,
    batch_size: int,
    *,
    source_projection: str | None = None,
) -> dict:
    canaries = compute_canary_vectors(encoder)
    kwargs: dict = {
        "encoder_identity": encoder.identity,
        "chunk_max_tokens": max_tokens,
        "batch_size": batch_size,
        "source_format": document.format,
        "canary_vectors": canaries,
    }
    if source_projection is not None:
        kwargs["projection_version"] = source_projection
    return build_indexing_identity(**kwargs)


def _key(document: TextDocument, canonical_sha256: str, identity: dict) -> IndexingKey:
    return IndexingKey(document.source_id, canonical_sha256, identity)


def http_encoder_factory(**kwargs):
    """Top-level picklable factory for isolated subprocess corpus builds."""
    from ..embedding.http_embedding import HttpEmbeddingEncoder

    return HttpEmbeddingEncoder(**kwargs)


def _build_corpus_from_factory(
    documents,
    directory,
    *,
    encoder_factory,
    encoder_kwargs: dict,
    max_tokens: int,
    batch_size: int,
    source_projection: str | None = None,
    embedding_cache_dir: str | Path | None = None,
):
    """Subprocess entrypoint reconstructing non-picklable encoder objects cleanly."""
    encoder = encoder_factory(**encoder_kwargs)
    return build_corpus(
        documents,
        directory,
        encoder=encoder,
        max_tokens=max_tokens,
        batch_size=batch_size,
        progress=None,
        source_projection=source_projection,
        embedding_cache_dir=embedding_cache_dir,
    )


class PersistentCorpusIndexer:
    """Orchestrates lease-fenced indexing into S3 bundles and optional Qdrant."""

    def __init__(
        self,
        store: S3CorpusStore,
        repository,
        work_root: str | Path,
        worker_id: str | None = None,
        lease_seconds: int = 60,
        qdrant_index=None,
        corpus_timeout_seconds: float | None = None,
        trace_id=None,
    ):
        self.store = store
        self.repository = repository
        self.work_root = Path(work_root)
        self.worker_id = worker_id or default_worker_id()
        self.lease_seconds = lease_seconds
        self.qdrant_index = qdrant_index
        self.corpus_timeout_seconds = corpus_timeout_seconds
        self.trace_id = trace_id

    def index(
        self,
        document: TextDocument,
        *,
        generation_id: uuid.UUID | str,
        canonical_sha256: str,
        encoder,
        max_tokens: int = 384,
        batch_size: int = 4,
        progress=None,
        canonical_assets: list[dict] | None = None,
        source_projection: str | None = None,
        embedding_cache_dir: str | Path | None = None,
        encoder_factory=None,
        encoder_factory_kwargs: dict | None = None,
    ) -> dict:
        started = time.perf_counter()
        identity = _identity(
            document,
            encoder,
            max_tokens,
            batch_size,
            source_projection=source_projection,
        )
        key = _key(document, canonical_sha256, identity)
        generation_id = uuid.UUID(str(generation_id))
        attempt_id = uuid.uuid4()
        claim = self.repository.start_indexing(
            generation_id,
            key,
            attempt_token=attempt_id,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        run = claim["run"]
        if not claim["claimed"]:
            return {"status": "already_verified", "run": run}
        run_id = run["id"]
        trace_id = self.trace_id or run_id
        directory = self.work_root / attempt_id.hex
        try:
            with (
                trace_span(
                    trace_id=trace_id,
                    stage="corpus_build",
                    version_id=document.source_id,
                ),
                LeaseHeartbeat(
                    lambda: self.repository.heartbeat_indexing(
                        run_id,
                        attempt_id,
                        worker_id=self.worker_id,
                        lease_seconds=self.lease_seconds,
                    ),
                    lease_seconds=self.lease_seconds,
                ),
            ):
                if self.corpus_timeout_seconds is None:
                    build_corpus(
                        [document],
                        directory,
                        encoder=encoder,
                        max_tokens=max_tokens,
                        batch_size=batch_size,
                        progress=progress,
                        source_projection=source_projection,
                        embedding_cache_dir=embedding_cache_dir,
                    )
                else:
                    if progress is not None:
                        raise ValueError(
                            "progress callbacks are not supported in isolated stages"
                        )
                    if encoder_factory is not None:
                        run_isolated(
                            _build_corpus_from_factory,
                            [document],
                            directory,
                            encoder_factory=encoder_factory,
                            encoder_kwargs=dict(encoder_factory_kwargs or {}),
                            max_tokens=max_tokens,
                            batch_size=batch_size,
                            source_projection=source_projection,
                            embedding_cache_dir=embedding_cache_dir,
                            timeout_seconds=self.corpus_timeout_seconds,
                            stage="corpus",
                            error_code="EMBEDDING_UNAVAILABLE",
                        )
                    else:
                        run_isolated(
                            build_corpus,
                            [document],
                            directory,
                            encoder=encoder,
                            max_tokens=max_tokens,
                            batch_size=batch_size,
                            progress=None,
                            source_projection=source_projection,
                            embedding_cache_dir=embedding_cache_dir,
                            timeout_seconds=self.corpus_timeout_seconds,
                            stage="corpus",
                            error_code="EMBEDDING_UNAVAILABLE",
                        )

            manifest_path = directory / "manifest.json"
            manifest = json.loads(manifest_path.read_text("utf-8"))
            manifest.update(
                {
                    "document_version_id": document.source_id,
                    "canonical_sha256": canonical_sha256,
                    "generation_id": str(generation_id),
                    "indexing_run_id": str(run_id),
                    "attempt_id": str(attempt_id),
                    "indexing_identity": identity,
                    "indexing_identity_hash": key.identity_hash,
                    **(
                        {
                            "canonical_assets_count": len(canonical_assets),
                            "canonical_assets": canonical_assets,
                        }
                        if canonical_assets
                        else {}
                    ),
                }
            )
            atomic_write_bytes(
                manifest_path,
                json.dumps(
                    manifest, ensure_ascii=False, sort_keys=True, allow_nan=False
                ).encode(),
            )
            with trace_span(
                trace_id=trace_id,
                stage="artifact_upload",
                version_id=document.source_id,
            ):
                reference = self.store.upload(
                    directory,
                    generation_id=str(generation_id),
                    document_version_id=document.source_id,
                    attempt_id=str(attempt_id),
                )
            with trace_span(
                trace_id=trace_id, stage="qdrant_upsert", version_id=document.source_id
            ):
                qdrant = (
                    self.qdrant_index.upload(directory, generation_id=generation_id)
                    if self.qdrant_index is not None
                    else None
                )
            with trace_span(
                trace_id=trace_id, stage="index_metadata", version_id=document.source_id
            ):
                verified = self.repository.complete_indexing(
                    run_id,
                    attempt_id,
                    artifact_manifest_key=reference.manifest_key,
                    artifact_manifest_sha256=reference.manifest_sha256,
                    qdrant_collection=(qdrant["collection"] if qdrant else None),
                )
            return {
                "status": "verified",
                "run": verified,
                "artifact": reference,
                "qdrant": qdrant,
                "directory": directory,
                "metrics": {
                    "attempt_seconds": time.perf_counter() - started,
                    "children": manifest["children"],
                    "eligible_children": manifest["eligible_children"],
                    "chunking_seconds": manifest["chunking_seconds"],
                    "embedding_stats": manifest["embedding_stats"],
                    "corpus_seconds": manifest["total_seconds"],
                    "corpus_bytes": sum(
                        path.stat().st_size
                        for path in directory.rglob("*")
                        if path.is_file()
                    ),
                },
            }
        except Exception as error:
            try:
                self.repository.fail_indexing(
                    run_id, attempt_id, error_code=type(error).__name__
                )
            except Exception as fail_err:  # noqa: BLE001 - preserve root error
                logger.warning(
                    "fail_indexing_record_failed run_id=%s err=%s",
                    run_id,
                    type(fail_err).__name__,
                )
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def load_verified(
        self,
        document: TextDocument,
        *,
        generation_id: uuid.UUID | str,
        canonical_sha256: str,
        encoder,
        destination: str | Path,
        max_tokens: int = 384,
        batch_size: int = 4,
        source_projection: str | None = None,
    ) -> dict:
        identity = _identity(
            document,
            encoder,
            max_tokens,
            batch_size,
            source_projection=source_projection,
        )
        key = _key(document, canonical_sha256, identity)
        run = self.repository.verified_run(generation_id, key)
        if run is None:
            raise ValueError("verified indexing run not found")
        reference = ArtifactReference(
            prefix=run["artifact_manifest_key"].rsplit("/", 1)[0],
            manifest_key=run["artifact_manifest_key"],
            manifest_sha256=run["artifact_manifest_sha256"],
        )
        return self.store.download(reference, destination)
