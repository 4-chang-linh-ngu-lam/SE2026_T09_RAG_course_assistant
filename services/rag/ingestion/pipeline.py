"""End-to-end raw -> IDP -> canonical -> indexing -> publication composition."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

from services.document.metadata import PostgresDocumentRepository
from services.document.object_store import DocumentArtifactStore

from ..indexing.persistent import PersistentCorpusIndexer
from ..indexing.rag_corpus import TextDocument
from ..worker.isolation import run_isolated
from ..worker.spans import trace_span
from .idp import run_idp
from .leases import LeaseHeartbeat, default_worker_id


class DocumentRagPipeline:
    def __init__(
        self,
        *,
        documents: PostgresDocumentRepository,
        artifacts: DocumentArtifactStore,
        indexer: PersistentCorpusIndexer,
        encoder,
        generation_id: uuid.UUID | str,
        work_root: str | Path,
        idp_runner=run_idp,
        max_tokens: int = 384,
        max_upload_bytes: int = 25 * 1024 * 1024,
        worker_id: str | None = None,
        lease_seconds: int = 60,
        idp_timeout_seconds: float | None = None,
        trace_id=None,
        publication_guard=None,
    ):
        self.documents = documents
        self.artifacts = artifacts
        self.indexer = indexer
        self.encoder = encoder
        self.generation_id = uuid.UUID(str(generation_id))
        self.work_root = Path(work_root)
        self.idp_runner = idp_runner
        self.max_tokens = max_tokens
        self.max_upload_bytes = max_upload_bytes
        self.worker_id = worker_id or default_worker_id()
        self.lease_seconds = lease_seconds
        self.idp_timeout_seconds = idp_timeout_seconds
        self.trace_id = trace_id or generation_id
        self.publication_guard = publication_guard

    def _check_publication_guard(self) -> None:
        if self.publication_guard is not None:
            self.publication_guard()

    def upload(
        self,
        filename: str,
        data: bytes,
        *,
        document_id: uuid.UUID | str | None = None,
        media_type: str = "text/markdown",
    ) -> dict:
        if not isinstance(data, bytes) or not data or len(data) > self.max_upload_bytes:
            raise ValueError(
                "upload must be nonempty bytes within the configured limit"
            )
        return self._upload(
            filename,
            lambda document_id, version_id, suffix: self.artifacts.upload_raw(
                document_id, version_id, suffix=suffix, data=data, media_type=media_type
            ),
            document_id=document_id,
            media_type=media_type,
        )

    def upload_stream(
        self,
        filename: str,
        stream,
        *,
        document_id: uuid.UUID | str | None = None,
        media_type: str = "application/octet-stream",
    ) -> dict:
        return self._upload(
            filename,
            lambda document_id, version_id, suffix: self.artifacts.upload_raw_stream(
                document_id,
                version_id,
                suffix=suffix,
                stream=stream,
                media_type=media_type,
                max_bytes=self.max_upload_bytes,
            ),
            document_id=document_id,
            media_type=media_type,
        )

    def _upload(self, filename: str, uploader, *, document_id, media_type: str) -> dict:
        name = Path(filename).name
        if name != filename or not name or len(name) > 256:
            raise ValueError("invalid filename")
        suffix = Path(name).suffix.lower()
        document_id = uuid.UUID(str(document_id)) if document_id else uuid.uuid4()
        version_id = uuid.uuid4()
        self.documents.ensure_document(document_id)
        started = time.perf_counter()
        with trace_span(
            trace_id=self.trace_id,
            stage="raw_upload",
            document_id=document_id,
            version_id=version_id,
        ):
            raw_key, source_sha256 = uploader(document_id, version_id, suffix)
        metrics = {"raw_upload_seconds": time.perf_counter() - started}
        try:
            self.documents.create_version(
                document_id,
                version_id,
                original_filename=name,
                media_type=media_type,
                byte_size=self.artifacts.storage.head(raw_key).size,
                source_sha256=source_sha256,
                raw_object_key=raw_key,
            )
        except Exception:
            self.artifacts.storage.delete(raw_key)
            raise
        return self.process_version(version_id, started=started, metrics=metrics)

    def process_version(
        self,
        version_id: uuid.UUID | str,
        *,
        started: float | None = None,
        metrics: dict | None = None,
    ) -> dict:
        started = time.perf_counter() if started is None else started
        metrics = {} if metrics is None else metrics
        version = self.documents.get_version(version_id)
        if version is None:
            raise ValueError("document version not found")
        if version["status"] == "INDEX_VERIFIED":
            self._check_publication_guard()
            with trace_span(
                trace_id=self.trace_id,
                stage="publication",
                document_id=version["document_id"],
                version_id=version_id,
            ):
                published = self.documents.publish(version_id)
            return {
                "status": "PUBLISHED",
                "document_id": version["document_id"],
                "document_version_id": version["id"],
                "indexing_run_id": version["indexing_run_id"],
                "published": published,
                "metrics": {**metrics, "total_seconds": time.perf_counter() - started},
            }
        if version["status"] in {"CANONICAL_READY", "INDEXING"}:
            canonical_dir = self.work_root / "canonical" / uuid.uuid4().hex
            _, text = self.artifacts.download_canonical(
                version["canonical_manifest_key"],
                canonical_dir,
                expected_manifest_sha256=version["canonical_manifest_sha256"],
            )
            return self._index_and_publish(
                version["document_id"],
                version["id"],
                text,
                version["canonical_sha256"],
                started,
                metrics,
                canonical_dir=canonical_dir,
            )
        attempt_id = uuid.uuid4()
        self.documents.begin_idp(
            version_id,
            attempt_id,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        try:
            raw_path = self.artifacts.download_raw(
                version["raw_object_key"],
                version["source_sha256"],
                self.work_root
                / "uploads"
                / f"{version_id.hex}{Path(version['original_filename']).suffix.lower()}",
            )
            output_directory = self.work_root / "idp" / attempt_id.hex
            idp_started = time.perf_counter()
            with (
                trace_span(
                    trace_id=self.trace_id,
                    stage="idp",
                    document_id=version["document_id"],
                    version_id=version_id,
                ),
                LeaseHeartbeat(
                    lambda: self.documents.heartbeat_idp(
                        version_id,
                        attempt_id,
                        worker_id=self.worker_id,
                        lease_seconds=self.lease_seconds,
                    ),
                    lease_seconds=self.lease_seconds,
                ),
            ):
                if self.idp_timeout_seconds is None:
                    _, quality_passed = self.idp_runner(raw_path, output_directory)
                else:
                    _, quality_passed = run_isolated(
                        self.idp_runner,
                        raw_path,
                        output_directory,
                        timeout_seconds=self.idp_timeout_seconds,
                        stage="idp",
                        error_code="OCR_UNAVAILABLE",
                    )
            metrics["idp_seconds"] = time.perf_counter() - idp_started
            canonical_started = time.perf_counter()
            with trace_span(
                trace_id=self.trace_id,
                stage="canonical_upload",
                document_id=version["document_id"],
                version_id=version_id,
            ):
                canonical = self.artifacts.upload_canonical(
                    version["document_id"],
                    version_id,
                    attempt_id,
                    output_directory,
                    expected_source_sha256=version["source_sha256"],
                )
            metrics["canonical_upload_seconds"] = (
                time.perf_counter() - canonical_started
            )
            metrics["canonical_bytes"] = canonical.bundle_bytes
            self.documents.complete_idp(
                version_id,
                attempt_id,
                quality_passed=quality_passed,
                canonical_manifest_key=canonical.manifest_key,
                canonical_manifest_sha256=canonical.manifest_sha256,
                canonical_sha256=canonical.canonical_sha256,
                idp_run_id=canonical.idp_run_id,
            )
            if not quality_passed:
                return {
                    "status": "NEEDS_REVIEW",
                    "document_id": version["document_id"],
                    "document_version_id": version_id,
                    "metrics": {
                        **metrics,
                        "total_seconds": time.perf_counter() - started,
                    },
                }
            return self._index_and_publish(
                version["document_id"],
                version_id,
                canonical.text,
                canonical.canonical_sha256,
                started,
                metrics,
                canonical_dir=output_directory,
            )
        except Exception as error:
            current = self.documents.get_version(version_id)
            if current and current["status"] == "PROCESSING":
                self.documents.fail_idp(version_id, attempt_id, type(error).__name__)
            raise

    def _extract_canonical_assets(
        self, version_id: uuid.UUID, canonical_dir: Path | None
    ) -> list[dict]:
        if canonical_dir is None:
            return []
        canonical_path = canonical_dir / "canonical.json"
        if not canonical_path.is_file():
            return []
        try:
            from ..idp.rag_bridge import canonical_to_rag_chunks

            chunks = canonical_to_rag_chunks(
                canonical_path, source_id=str(version_id), base_dir=canonical_dir
            )
            assets = []
            for ch in chunks:
                for asset in ch.get("assets") or ():
                    assets.append(
                        {
                            **asset,
                            "chunk_section_path": list(ch.get("section_path", ())),
                            "page_number": ch.get("page_number"),
                        }
                    )
            return assets
        except Exception:
            return []

    def _index_and_publish(
        self,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        text: str,
        canonical_sha256: str,
        started: float,
        metrics: dict,
        *,
        canonical_dir: Path | None = None,
    ) -> dict:
        self._check_publication_guard()
        self.documents.mark_indexing(version_id)
        index_started = time.perf_counter()
        canonical_assets = self._extract_canonical_assets(version_id, canonical_dir)
        with trace_span(
            trace_id=self.trace_id,
            stage="indexing",
            document_id=document_id,
            version_id=version_id,
        ):
            indexed = self.indexer.index(
                TextDocument(str(version_id), text),
                generation_id=self.generation_id,
                canonical_sha256=canonical_sha256,
                encoder=self.encoder,
                max_tokens=self.max_tokens,
                **(
                    {"canonical_assets": canonical_assets}
                    if canonical_assets
                    else {}
                ),
            )
        metrics.update(indexed.get("metrics", {}))
        self.documents.mark_index_verified(
            version_id,
            indexing_run_id=indexed["run"]["id"],
            generation_id=self.generation_id,
        )
        metrics["indexing_seconds"] = time.perf_counter() - index_started
        self._check_publication_guard()
        publish_started = time.perf_counter()
        with trace_span(
            trace_id=self.trace_id,
            stage="publication",
            document_id=document_id,
            version_id=version_id,
        ):
            published = self.documents.publish(version_id)
        metrics["publication_seconds"] = time.perf_counter() - publish_started
        metrics["total_seconds"] = time.perf_counter() - started
        return {
            "status": "PUBLISHED",
            "document_id": document_id,
            "document_version_id": version_id,
            "indexing_run_id": indexed["run"]["id"],
            "published": published,
            "metrics": metrics,
        }
