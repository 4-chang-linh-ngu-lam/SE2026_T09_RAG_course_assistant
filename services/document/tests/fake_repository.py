from __future__ import annotations

import copy
import uuid

from services.document.metadata import DocumentAttemptConflict, DocumentPublicationError


class InMemoryDocumentRepository:
    def __init__(self, *, allow_hard_delete=False):
        self.allow_hard_delete = allow_hard_delete
        self.documents = {}
        self.versions = {}
        self.deletion_jobs = {}

    def ensure_document(self, document_id):
        document_id = uuid.UUID(str(document_id))
        value = self.documents.setdefault(
            document_id,
            {
                "id": document_id,
                "active_version_id": None,
                "deleted_at": None,
                "deletion_mode": "NONE",
                "deletion_status": "ACTIVE",
                "deletion_reason_code": None,
                "deletion_requested_by": None,
                "deletion_requested_at": None,
            },
        )
        return copy.deepcopy(value)

    def get_document(self, document_id):
        value = self.documents.get(uuid.UUID(str(document_id)))
        return copy.deepcopy(value) if value else None

    def get_version(self, version_id):
        value = self.versions.get(uuid.UUID(str(version_id)))
        return copy.deepcopy(value) if value else None

    def artifact_references(self):
        return copy.deepcopy(list(self.versions.values()))

    def lineage_for_document(self, document_id):
        return copy.deepcopy(
            [
                value
                for value in self.versions.values()
                if value["document_id"] == uuid.UUID(str(document_id))
            ]
        )

    def create_version(self, document_id, version_id, **fields):
        document_id = uuid.UUID(str(document_id))
        version_id = uuid.UUID(str(version_id))
        document = self.documents[document_id]
        if document["deleted_at"] is not None:
            raise DocumentPublicationError("document is deleted")
        sequence = 1 + max(
            (
                v["sequence"]
                for v in self.versions.values()
                if v["document_id"] == document_id
            ),
            default=0,
        )
        value = {
            "id": version_id,
            "document_id": document_id,
            "sequence": sequence,
            "status": "UPLOADED",
            "processing_attempt_token": None,
            "canonical_manifest_key": None,
            "canonical_manifest_sha256": None,
            "canonical_sha256": None,
            "idp_run_id": None,
            "indexing_run_id": None,
            "generation_id": None,
            "error_code": None,
            **fields,
        }
        self.versions[version_id] = value
        return copy.deepcopy(value)

    def begin_idp(self, version_id, attempt_token, **kwargs):
        version = self.versions[uuid.UUID(str(version_id))]
        attempt_token = uuid.UUID(str(attempt_token))
        if (
            version["status"] == "PROCESSING"
            and version["processing_attempt_token"] != attempt_token
        ):
            raise DocumentAttemptConflict("attempt already owned")
        if version["status"] not in {
            "UPLOADED",
            "PROCESSING",
            "FAILED",
            "NEEDS_REVIEW",
        }:
            raise DocumentAttemptConflict("invalid start state")
        version.update(
            status="PROCESSING", processing_attempt_token=attempt_token, error_code=None
        )
        return copy.deepcopy(version)

    def heartbeat_idp(self, version_id, attempt_token, **kwargs):
        version = self.versions[uuid.UUID(str(version_id))]
        if version["processing_attempt_token"] != uuid.UUID(str(attempt_token)):
            raise DocumentAttemptConflict("stale lease")

    def complete_idp(self, version_id, attempt_token, **fields):
        version = self.versions[uuid.UUID(str(version_id))]
        if version["processing_attempt_token"] != uuid.UUID(str(attempt_token)):
            raise DocumentAttemptConflict("stale attempt")
        quality_passed = fields.pop("quality_passed")
        version.update(fields)
        version["status"] = "CANONICAL_READY" if quality_passed else "NEEDS_REVIEW"
        return copy.deepcopy(version)

    def fail_idp(self, version_id, attempt_token, error_code):
        version = self.versions[uuid.UUID(str(version_id))]
        if version["status"] != "PROCESSING" or version[
            "processing_attempt_token"
        ] != uuid.UUID(str(attempt_token)):
            raise DocumentAttemptConflict("stale attempt")
        version.update(status="FAILED", error_code=error_code)

    def mark_indexing(self, version_id):
        version = self.versions[uuid.UUID(str(version_id))]
        if version["status"] not in {"CANONICAL_READY", "INDEXING"}:
            raise DocumentPublicationError("not ready for indexing")
        version["status"] = "INDEXING"
        return copy.deepcopy(version)

    def mark_index_verified(self, version_id, *, indexing_run_id, generation_id):
        version = self.versions[uuid.UUID(str(version_id))]
        if version["status"] != "INDEXING":
            raise DocumentPublicationError("not awaiting indexing")
        version.update(
            status="INDEX_VERIFIED",
            indexing_run_id=uuid.UUID(str(indexing_run_id)),
            generation_id=uuid.UUID(str(generation_id)),
        )
        return copy.deepcopy(version)

    def publish(self, version_id):
        candidate = self.versions[uuid.UUID(str(version_id))]
        if candidate["status"] != "INDEX_VERIFIED":
            raise DocumentPublicationError("version is not verified")
        document = self.documents[candidate["document_id"]]
        if document["deleted_at"] is not None:
            raise DocumentPublicationError("document is deleted")
        if document["active_version_id"] == candidate["id"]:
            return copy.deepcopy(candidate)
        if document["active_version_id"] is not None:
            current = self.versions[document["active_version_id"]]
            if candidate["sequence"] <= current["sequence"]:
                raise DocumentPublicationError(
                    "publication cannot move to an older sequence"
                )
        if not candidate["canonical_manifest_key"] or not candidate["canonical_sha256"]:
            raise DocumentPublicationError("canonical reference is incomplete")
        document["active_version_id"] = candidate["id"]
        return copy.deepcopy(candidate)

    def request_delete(
        self, document_id, *, requested_by, reason_code, mode="SOFT_DELETE"
    ):
        if mode == "HARD_DELETE" and not self.allow_hard_delete:
            raise DocumentPublicationError("hard delete must be explicitly enabled")
        document_id = uuid.UUID(str(document_id))
        job = self.deletion_jobs.get(document_id)
        if job is None:
            job = {
                "document_id": document_id,
                "mode": mode,
                "status": "PENDING",
                "requested_by": uuid.UUID(str(requested_by)),
                "reason_code": reason_code,
            }
            self.deletion_jobs[document_id] = job
        document = self.documents[document_id]
        document.update(
            deleted_at="now",
            deletion_mode=mode,
            deletion_status="DELETING",
            deletion_reason_code=reason_code,
            deletion_requested_by=uuid.UUID(str(requested_by)),
            deletion_requested_at="now",
            active_version_id=None,
        )
        return copy.deepcopy(job)

    def get_deletion_job(self, document_id):
        value = self.deletion_jobs.get(uuid.UUID(str(document_id)))
        return copy.deepcopy(value) if value else None

    def claim_deletion(self, document_id, attempt_token, **kwargs):
        job = self.deletion_jobs[uuid.UUID(str(document_id))]
        if job["status"] == "DONE":
            return {"run": copy.deepcopy(job), "claimed": False}
        job.update(status="RUNNING", attempt_token=uuid.UUID(str(attempt_token)))
        return {"run": copy.deepcopy(job), "claimed": True}

    def heartbeat_deletion(self, document_id, attempt_token, **kwargs):
        return None

    def complete_deletion(self, document_id, attempt_token):
        document_id = uuid.UUID(str(document_id))
        job = self.deletion_jobs[document_id]
        if job["attempt_token"] != uuid.UUID(str(attempt_token)):
            raise DocumentAttemptConflict("stale deletion")
        job["status"] = "DONE"
        if job["mode"] == "HARD_DELETE":
            for version in self.versions.values():
                if version["document_id"] == document_id:
                    version["status"] = "DELETED"
        self.documents[document_id]["deletion_status"] = "DELETED"
        return copy.deepcopy(job)

    def fail_deletion(self, document_id, attempt_token, error_code):
        job = self.deletion_jobs[uuid.UUID(str(document_id))]
        job.update(status="FAILED", error_code=error_code)

    def restore_document(self, document_id, *, version_id):
        document = self.documents[uuid.UUID(str(document_id))]
        version = self.versions[uuid.UUID(str(version_id))]
        if version["status"] != "INDEX_VERIFIED":
            raise DocumentPublicationError("invalid restore candidate")
        document.update(deleted_at=None, deletion_mode="NONE", deletion_status="ACTIVE")
        document["active_version_id"] = version["id"]
        return copy.deepcopy(document)

    def active_version(self, document_id):
        document = self.documents[uuid.UUID(str(document_id))]
        if document["active_version_id"] is None:
            return None
        return copy.deepcopy(self.versions[document["active_version_id"]])
