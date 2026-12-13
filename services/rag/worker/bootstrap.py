"""Composition root for API-owned worker lifecycle and durable job commands."""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

from sqlalchemy import create_engine

from services.document.metadata import PostgresDocumentRepository
from services.document.object_store import DocumentArtifactStore
from services.rag.idp.vlm_retry import S3VlmRetrySweeper, VlmRetrySweeper
from services.rag.indexing.metadata import PostgresIndexingRepository
from services.rag.indexing.qdrant_store import QdrantCorpusIndex
from services.rag.ingestion.deletion import DeletionService
from services.rag.ingestion.idp import run_idp
from services.rag.ingestion.lineage import LineageService
from services.rag.ingestion.reconcile import ArtifactReconciler
from services.rag.storage.s3 import S3Storage

from .audit import AuditService, audit_event
from .executor import JobRunner
from .job_repository import JobRepository
from .scheduler import WorkerManager
from .secret_loader import runtime_secret
from .worker_metrics import WorkerMetrics

LOGGER = logging.getLogger("services.rag.worker.bootstrap")


def _build_vlm_retry_sweeper(
    work_root: Path,
    *,
    documents=None,
    document_storage=None,
    jobs=None,
    indexing=None,
    encoder=None,
) -> VlmRetrySweeper | S3VlmRetrySweeper | None:
    enabled = os.environ.get("RAG_ENABLE_VLM_RETRY_SWEEPER", "false").lower() in {
        "1",
        "true",
        "yes",
    }
    if not enabled:
        return None
    api_key = runtime_secret("RAG_VLM_API_KEY") or runtime_secret("NVIDIA_API_KEY")
    if not api_key:
        LOGGER.warning(
            "RAG_ENABLE_VLM_RETRY_SWEEPER is enabled but no VLM API key is configured; sweeper disabled"
        )
        return None
    from services.rag.generation.llm_client import OpenAICompatGenerator
    from services.rag.idp.vlm_enricher import DEFAULT_VLM_MODEL

    base_url = os.environ.get(
        "RAG_VLM_BASE_URL",
        os.environ.get("RAG_LLM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
    )
    model = os.environ.get("RAG_VLM_MODEL", DEFAULT_VLM_MODEL)
    generator = OpenAICompatGenerator(
        api_key=api_key,
        model=model,
        base_url=base_url,
        enable_thinking=False,
        max_tokens=1024,
        max_retries=2,
        timeout_s=float(os.environ.get("RAG_VLM_TIMEOUT_SECONDS", "45")),
    )
    max_retries = int(os.environ.get("RAG_VLM_RETRY_MAX_RETRIES", "3"))
    base_backoff = float(os.environ.get("RAG_VLM_RETRY_BACKOFF_SECONDS", "300"))
    if documents is not None and document_storage is not None:
        artifacts = DocumentArtifactStore(document_storage)

        def _enqueue_reindex(version: dict, uploaded) -> None:
            if jobs is None or indexing is None or encoder is None:
                return
            generation = indexing.create_generation(
                f"vlm-retry-{uuid.uuid4()}",
                {"encoder": encoder.identity, "semantic_quality": False},
            )
            tenant_id = version.get("tenant_id") or uuid.UUID(int=0)
            job_id = uuid.uuid4()
            jobs.enqueue(
                job_id=job_id,
                job_type="RETRY_INDEXING",
                document_id=version["document_id"],
                version_id=version["id"],
                tenant_id=tenant_id,
                payload={
                    "generation_id": str(generation["id"]),
                    "canonical_manifest_key": uploaded.manifest_key,
                    "canonical_manifest_sha256": uploaded.manifest_sha256,
                    "reason": "vlm_figure_retry_recovered",
                },
                audit=audit_event(
                    action="RETRY",
                    outcome="ACCEPTED",
                    actor_type="INTERNAL_SERVICE",
                    tenant_id=tenant_id,
                    document_id=version["document_id"],
                    job_id=job_id,
                    details={"reason": "vlm_figure_retry_recovered"},
                ),
            )

        return S3VlmRetrySweeper(
            documents=documents,
            artifacts=artifacts,
            generator=generator,
            on_reupload=_enqueue_reindex,
            max_retries=max_retries,
            base_backoff_seconds=base_backoff,
        )
    return VlmRetrySweeper(
        lambda: work_root.rglob("canonical.json"),
        generator=generator,
        max_retries=max_retries,
        base_backoff_seconds=base_backoff,
    )


class Runtime:
    def __init__(
        self,
        *,
        encoder,
        idp_runner=None,
        work_root: str | Path | None = None,
        enable_workers: bool | None = None,
        vlm_retry_sweeper=None,
    ):
        self.encoder = encoder
        self.idp_runner = idp_runner
        if enable_workers is None:
            enable_workers = (
                os.environ.get("RAG_ENABLE_WORKERS", "true").lower()
                not in {"0", "false", "no"}
            )
        self.enable_workers = bool(enable_workers)
        self.work_root = Path(
            work_root or os.environ.get("RAG_WORK_ROOT", ".pytest_cache/rag-worker")
        )
        statement_timeout = int(os.environ.get("RAG_DB_STATEMENT_TIMEOUT_MS", "60000"))
        database_options = {
            "connect_timeout": int(
                os.environ.get("RAG_DB_CONNECT_TIMEOUT_SECONDS", "5")
            ),
            "options": (
                f"-c statement_timeout={statement_timeout} "
                f"-c idle_in_transaction_session_timeout={statement_timeout}"
            ),
        }
        pool_options = {
            "pool_size": int(os.environ.get("RAG_DB_POOL_SIZE", "5")),
            "max_overflow": int(os.environ.get("RAG_DB_MAX_OVERFLOW", "4")),
            "pool_timeout": int(os.environ.get("RAG_DB_POOL_TIMEOUT_SECONDS", "5")),
        }
        self.document_engine = create_engine(
            runtime_secret("DOCUMENT_DATABASE_URL"),
            connect_args=database_options,
            **pool_options,
        )
        self.ai_engine = create_engine(
            runtime_secret("RAG_DATABASE_URL"),
            connect_args=database_options,
            **pool_options,
        )
        self.documents = PostgresDocumentRepository(self.document_engine)
        self.indexing = PostgresIndexingRepository(self.ai_engine)
        storage_options = {
            "endpoint_url": os.environ.get("RAG_S3_ENDPOINT_URL"),
            "access_key_id": runtime_secret("RAG_S3_ACCESS_KEY"),
            "secret_access_key": runtime_secret("RAG_S3_SECRET_KEY"),
            "region_name": os.environ.get("RAG_S3_REGION", "us-east-1"),
        }
        bucket = os.environ["RAG_S3_BUCKET"]
        self.input_storage = S3Storage(
            bucket,
            key_prefix="uploads",
            read_only=True,
            capabilities={"read", "list"},
            **storage_options,
        )
        artifact_capabilities = {"read", "write", "delete", "list"}
        self.document_storage = S3Storage(
            bucket,
            key_prefix="documents",
            capabilities=artifact_capabilities,
            **storage_options,
        )
        self.ai_storage = S3Storage(
            bucket,
            key_prefix="ai/corpora",
            capabilities=artifact_capabilities,
            **storage_options,
        )
        self.cleanup_storage = S3Storage(
            bucket, capabilities=artifact_capabilities, **storage_options
        )
        self.jobs = JobRepository(
            self.document_engine,
            per_tenant_running=int(os.environ.get("RAG_TENANT_RUNNING_LIMIT", "1")),
            global_running=int(os.environ.get("RAG_GLOBAL_RUNNING_LIMIT", "4")),
            per_tenant_queued=int(os.environ.get("RAG_TENANT_QUEUE_LIMIT", "20")),
            global_queued=int(os.environ.get("RAG_GLOBAL_QUEUE_LIMIT", "100")),
        )
        self.audit = AuditService(self.document_engine)
        self.qdrant = None
        self.qdrant_index = None
        if os.environ.get("QDRANT_URL"):
            from qdrant_client import QdrantClient

            self.qdrant = QdrantClient(
                url=os.environ["QDRANT_URL"],
                api_key=runtime_secret("QDRANT_API_KEY"),
                timeout=float(os.environ.get("RAG_QDRANT_TIMEOUT_SECONDS", "60")),
            )
            self.qdrant_index = QdrantCorpusIndex(self.qdrant)
        self.runner = JobRunner(
            job_repository=self.jobs,
            documents=self.documents,
            indexing=self.indexing,
            input_storage=self.input_storage,
            document_storage=self.document_storage,
            ai_storage=self.ai_storage,
            cleanup_storage=self.cleanup_storage,
            encoder=encoder,
            work_root=self.work_root,
            qdrant_index=self.qdrant_index,
            idp_runner=idp_runner or run_idp,
            max_upload_bytes=int(
                os.environ.get("RAG_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024))
            ),
            idp_timeout_seconds=float(os.environ.get("RAG_IDP_TIMEOUT_SECONDS", "900")),
            corpus_timeout_seconds=float(
                os.environ.get("RAG_CORPUS_TIMEOUT_SECONDS", "600")
            ),
        )
        self.reconciler = ArtifactReconciler(
            self.cleanup_storage,
            self.documents,
            self.indexing,
        )
        self.vlm_retry_sweeper = (
            vlm_retry_sweeper
            if vlm_retry_sweeper is not None
            else _build_vlm_retry_sweeper(
                self.work_root,
                documents=self.documents,
                document_storage=self.document_storage,
                jobs=self.jobs,
                indexing=self.indexing,
                encoder=self.encoder,
            )
        )
        metrics = WorkerMetrics(
            queue_age_threshold=float(
                os.environ.get("RAG_ALERT_QUEUE_AGE_SECONDS", "300")
            ),
            retry_ratio_threshold=float(os.environ.get("RAG_ALERT_RETRY_RATIO", "0.2")),
        )
        self.manager = WorkerManager(
            self.jobs,
            self.runner,
            reconciler=self.reconciler,
            vlm_retry_sweeper=self.vlm_retry_sweeper,
            vlm_retry_seconds=float(
                os.environ.get("RAG_VLM_RETRY_SECONDS", "300")
            ),
            job_threads=int(os.environ.get("RAG_WORKER_CONCURRENCY", "1")),
            metrics=metrics,
        )

    def start(self) -> None:
        if self.enable_workers:
            self.manager.start()

    def stop(self) -> bool:
        stopped = self.manager.stop() if self.manager.threads else True
        self.document_engine.dispose()
        self.ai_engine.dispose()
        if self.qdrant:
            self.qdrant.close()
        return stopped

    def enqueue_upload(
        self, *, source_key: str, tenant_id: str, priority: int = 100
    ) -> dict:
        tenant_id = uuid.UUID(str(tenant_id))
        source_prefix = f"uploads/{tenant_id}/"
        if not source_key.startswith(source_prefix):
            raise PermissionError("source_key is outside the tenant upload prefix")
        relative = source_key[len(source_prefix) :]
        if (
            not relative
            or "\\" in source_key
            or any(part in {"", ".", ".."} for part in relative.split("/"))
        ):
            raise ValueError("source_key must be a safe relative S3 object key")
        self.jobs.assert_capacity(tenant_id)
        document_id = uuid.uuid4()
        generation = self.indexing.create_generation(
            f"api-{uuid.uuid4()}",
            {"encoder": self.encoder.identity, "semantic_quality": False},
        )
        filename = source_key.rsplit("/", 1)[-1]
        job_id = uuid.uuid4()
        import mimetypes

        return self.jobs.enqueue(
            job_id=job_id,
            job_type="UPLOAD",
            document_id=document_id,
            version_id=None,
            tenant_id=tenant_id,
            priority=priority,
            payload={
                "source_key": source_key,
                "filename": filename,
                "media_type": mimetypes.guess_type(filename)[0]
                or "application/octet-stream",
                "generation_id": str(generation["id"]),
            },
            audit=audit_event(
                action="UPLOAD",
                outcome="ACCEPTED",
                actor_type="INTERNAL_SERVICE",
                tenant_id=tenant_id,
                document_id=document_id,
                job_id=job_id,
                details={"source_prefix": source_prefix},
            ),
        )

    def retry(self, job_id: str, *, indexing: bool = False) -> dict:
        current = self.jobs.get(job_id)
        if current is None:
            raise ValueError("job not found")
        return self.jobs.retry(
            job_id,
            job_type="RETRY_INDEXING" if indexing else "RETRY_IDP",
            audit=audit_event(
                action="RETRY",
                outcome="ACCEPTED",
                actor_type="INTERNAL_SERVICE",
                tenant_id=current["tenant_id"],
                document_id=current["document_id"],
                job_id=current["id"],
            ),
        )

    def review(
        self,
        job_id: str,
        *,
        decision: str,
        reviewed_by: str,
        reason_code: str,
    ) -> dict:
        current = self.jobs.get(job_id)
        if current is None:
            raise ValueError("job not found")
        if current["status"] != "NEEDS_REVIEW" or decision != "RETRY_IDP":
            raise ValueError(
                "only a needs-review IDP job can be retried; quality cannot be overridden"
            )
        return self.jobs.retry(
            job_id,
            job_type="RETRY_IDP",
            audit=audit_event(
                action="REVIEW",
                outcome="ACCEPTED",
                actor_type="USER",
                actor_id=reviewed_by,
                tenant_id=current["tenant_id"],
                document_id=current["document_id"],
                job_id=current["id"],
                reason_code=reason_code,
            ),
        )

    def delete(
        self, document_id: str, *, requested_by: str, reason_code: str, mode: str
    ) -> dict:
        service = DeletionService(
            self.documents,
            self.indexing,
            self.cleanup_storage,
            qdrant_index=self.qdrant_index,
        )
        service.request(
            document_id,
            requested_by=requested_by,
            reason_code=reason_code,
            mode=mode,
        )
        job_id = uuid.uuid4()
        return self.jobs.enqueue(
            job_id=job_id,
            job_type="DELETE",
            document_id=document_id,
            version_id=None,
            tenant_id=requested_by,
            payload={"mode": mode, "reason_code": reason_code},
            audit=audit_event(
                action="DELETE",
                outcome="ACCEPTED",
                actor_type="USER",
                actor_id=requested_by,
                document_id=document_id,
                job_id=job_id,
                reason_code=reason_code,
            ),
        )

    def restore(self, document_id: str) -> dict:
        self.audit.record(
            action="RESTORE",
            outcome="REQUESTED",
            actor_type="INTERNAL_SERVICE",
            document_id=document_id,
        )
        try:
            restored = DeletionService(
                self.documents,
                self.indexing,
                self.cleanup_storage,
                qdrant_index=self.qdrant_index,
            ).restore(document_id)
        except Exception:
            self.audit.record(
                action="RESTORE",
                outcome="FAILED",
                actor_type="INTERNAL_SERVICE",
                document_id=document_id,
            )
            raise
        self.audit.record(
            action="RESTORE",
            outcome="SUCCEEDED",
            actor_type="INTERNAL_SERVICE",
            document_id=document_id,
            details={"version_id": restored["active_version_id"]},
        )
        return restored

    def lineage(self, document_id: str) -> dict:
        return LineageService(self.documents, self.indexing).document(document_id)
