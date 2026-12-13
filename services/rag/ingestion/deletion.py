"""Idempotent logical deletion, derived cleanup and soft-delete recovery."""

from __future__ import annotations

import uuid

from .leases import LeaseHeartbeat, default_worker_id


class DeletionService:
    def __init__(
        self,
        documents,
        indexing,
        storage,
        *,
        qdrant_index=None,
        worker_id: str | None = None,
        lease_seconds: int = 60,
    ):
        self.documents = documents
        self.indexing = indexing
        self.storage = storage
        self.qdrant_index = qdrant_index
        self.worker_id = worker_id or default_worker_id()
        self.lease_seconds = lease_seconds

    def request(
        self, document_id, *, requested_by, reason_code: str, mode: str = "SOFT_DELETE"
    ) -> dict:
        return self.documents.request_delete(
            document_id,
            requested_by=requested_by,
            reason_code=reason_code,
            mode=mode,
        )

    def run_next(self, document_id) -> dict:
        document_id = uuid.UUID(str(document_id))
        attempt_id = uuid.uuid4()
        claim = self.documents.claim_deletion(
            document_id,
            attempt_id,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if not claim["claimed"]:
            return {"status": "already_done", "job": claim["run"]}
        try:
            job = claim["run"]
            if job["mode"] == "HARD_DELETE":
                with LeaseHeartbeat(
                    lambda: self.documents.heartbeat_deletion(
                        document_id,
                        attempt_id,
                        worker_id=self.worker_id,
                        lease_seconds=self.lease_seconds,
                    ),
                    lease_seconds=self.lease_seconds,
                ):
                    self._delete_derived(document_id)
            completed = self.documents.complete_deletion(document_id, attempt_id)
            return {"status": "deleted", "job": completed}
        except Exception as error:
            self.documents.fail_deletion(document_id, attempt_id, type(error).__name__)
            raise

    def _objects(self, prefix: str) -> list[str]:
        return [item["Key"] for item in self.storage.list(prefix)]

    def _delete_prefix(self, prefix: str) -> None:
        for key in self._objects(prefix):
            self.storage.delete(key)
        if self._objects(prefix):
            raise RuntimeError(f"artifact cleanup did not complete for {prefix}")

    def _delete_derived(self, document_id: uuid.UUID) -> None:
        versions = self.documents.lineage_for_document(document_id)
        version_ids = [str(version["id"]) for version in versions]
        runs = self.indexing.lineage_for_versions(version_ids)
        if self.qdrant_index is not None:
            generations = {
                run["generation_id"]
                for run in runs
                if run.get("generation_id") is not None
            }
            for generation_id in generations:
                self._delete_qdrant_version(generation_id, version_ids)
        for version in versions:
            self.storage.delete(version["raw_object_key"])
            if version.get("canonical_manifest_key"):
                self._delete_prefix(
                    version["canonical_manifest_key"].rsplit("/", 1)[0] + "/"
                )
        for run in runs:
            if run.get("artifact_manifest_key"):
                self._delete_prefix(
                    run["artifact_manifest_key"].rsplit("/", 1)[0] + "/"
                )
        self.indexing.mark_deleted(version_ids)

    def _delete_qdrant_version(self, generation_id, version_ids) -> None:
        for version_id in version_ids:
            self.qdrant_index.delete_version(
                generation_id=generation_id,
                document_version_id=version_id,
            )

    def restore(self, document_id) -> dict:
        versions = self.documents.lineage_for_document(document_id)
        candidates = [
            version
            for version in versions
            if version["status"] == "INDEX_VERIFIED"
            and version.get("canonical_manifest_key")
        ]
        candidates.sort(key=lambda version: version["sequence"], reverse=True)
        for version in candidates:
            if self.storage.head(version["canonical_manifest_key"]):
                return self.documents.restore_document(
                    document_id, version_id=version["id"]
                )
        raise ValueError("cannot restore without a verified canonical artifact")
