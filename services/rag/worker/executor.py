"""Execute durable jobs through the existing ingestion and deletion pipelines."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

from services.document.object_store import DocumentArtifactStore
from services.rag.indexing.artifact_store import S3CorpusStore
from services.rag.indexing.persistent import PersistentCorpusIndexer
from services.rag.ingestion.deletion import DeletionService
from services.rag.ingestion.idp import run_idp
from services.rag.ingestion.pipeline import DocumentRagPipeline


def _json_default(value):
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unsupported job result value: {type(value).__name__}")


def _json_result(value: dict) -> dict:
    return json.loads(json.dumps(value, default=_json_default, allow_nan=False))


class JobRunner:
    def __init__(
        self,
        *,
        documents,
        indexing,
        input_storage,
        document_storage,
        ai_storage,
        cleanup_storage,
        encoder,
        work_root,
        qdrant_index=None,
        worker_id=None,
        idp_runner=run_idp,
        max_tokens: int = 384,
        max_upload_bytes: int = 25 * 1024 * 1024,
        lease_seconds: int = 60,
        idp_timeout_seconds: float | None = None,
        corpus_timeout_seconds: float | None = None,
        job_repository=None,
    ):
        self.documents = documents
        self.indexing = indexing
        self.input_storage = input_storage
        self.document_storage = document_storage
        self.ai_storage = ai_storage
        self.cleanup_storage = cleanup_storage
        self.encoder = encoder
        self.work_root = Path(work_root)
        self.qdrant_index = qdrant_index
        self.worker_id = worker_id
        self.idp_runner = idp_runner
        self.max_tokens = max_tokens
        self.max_upload_bytes = max_upload_bytes
        self.lease_seconds = lease_seconds
        self.idp_timeout_seconds = idp_timeout_seconds
        self.corpus_timeout_seconds = corpus_timeout_seconds
        self.job_repository = job_repository

    def _pipeline(self, job: dict) -> DocumentRagPipeline:
        generation_id = job["payload"]["generation_id"]
        indexer = PersistentCorpusIndexer(
            S3CorpusStore(self.ai_storage),
            self.indexing,
            self.work_root / job["id"].hex / "indexing",
            qdrant_index=self.qdrant_index,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            corpus_timeout_seconds=self.corpus_timeout_seconds,
            trace_id=job["id"],
        )
        return DocumentRagPipeline(
            documents=self.documents,
            artifacts=DocumentArtifactStore(self.document_storage),
            indexer=indexer,
            encoder=self.encoder,
            generation_id=generation_id,
            work_root=self.work_root / job["id"].hex / "ingestion",
            idp_runner=self.idp_runner,
            max_tokens=self.max_tokens,
            max_upload_bytes=self.max_upload_bytes,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            idp_timeout_seconds=self.idp_timeout_seconds,
            trace_id=job["id"],
            publication_guard=self._publication_guard(job),
        )

    def _publication_guard(self, job):
        if self.job_repository is None:
            return None
        return lambda: self.job_repository.heartbeat(
            job["id"], job["attempt_token"], lease_seconds=self.lease_seconds
        )

    def run(self, job: dict) -> dict:
        job_type = job["job_type"]
        if job_type == "DELETE":
            return _json_result(
                DeletionService(
                    self.documents,
                    self.indexing,
                    self.cleanup_storage,
                    qdrant_index=self.qdrant_index,
                    worker_id=self.worker_id,
                    lease_seconds=self.lease_seconds,
                ).run_next(job["document_id"])
            )
        pipeline = self._pipeline(job)
        if job_type in {"RETRY_IDP", "RETRY_INDEXING"}:
            return _json_result(pipeline.process_version(job["version_id"]))
        if job_type != "UPLOAD":
            raise ValueError("unsupported job type")
        body = self.input_storage.open(job["payload"]["source_key"])
        try:
            return _json_result(
                pipeline.upload_stream(
                    job["payload"]["filename"],
                    body,
                    document_id=job["document_id"],
                    media_type=job["payload"]["media_type"],
                )
            )
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
