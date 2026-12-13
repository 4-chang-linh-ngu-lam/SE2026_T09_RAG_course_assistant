"""Grace-period orphan detection using database references as the protection set."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class ArtifactReconciler:
    def __init__(self, storage, documents, indexing, *, grace_seconds: int = 86400):
        if grace_seconds < 0:
            raise ValueError("grace period cannot be negative")
        self.storage = storage
        self.documents = documents
        self.indexing = indexing
        self.grace_seconds = grace_seconds

    def _objects(self, prefix: str) -> list[dict]:
        return self.storage.list(prefix)

    def scan(self, *, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        cutoff = now - timedelta(seconds=self.grace_seconds)
        protected_exact = set()
        protected_prefixes = set()
        missing = []
        for version in self.documents.artifact_references():
            if version.get("status") == "DELETED":
                continue
            raw_key = version.get("raw_object_key")
            if raw_key:
                protected_exact.add(raw_key)
                if not self.storage.head(raw_key):
                    missing.append(raw_key)
            manifest_key = version.get("canonical_manifest_key")
            if manifest_key:
                protected_prefixes.add(manifest_key.rsplit("/", 1)[0] + "/")
                if not self.storage.head(manifest_key):
                    missing.append(manifest_key)
            attempt = version.get("processing_attempt_token")
            if version.get("status") == "PROCESSING" and attempt:
                protected_prefixes.add(
                    f"documents/{version['document_id']}/versions/{version['id']}/canonical/{attempt}/"
                )
        for run in self.indexing.artifact_references():
            if run.get("status") == "DELETED":
                continue
            key = run.get("artifact_manifest_key")
            if key:
                protected_prefixes.add(key.rsplit("/", 1)[0] + "/")
                if not self.storage.head(key):
                    missing.append(key)
        candidates = []
        for prefix in ("documents/", "ai/corpora/"):
            for item in self._objects(prefix):
                modified = item.get("LastModified")
                if modified is not None and modified >= cutoff:
                    continue
                key = item["Key"]
                if key not in protected_exact and not any(
                    key.startswith(prefix) for prefix in protected_prefixes
                ):
                    candidates.append(key)
        return {
            "dry_run": True,
            "orphans": sorted(set(candidates)),
            "missing_artifacts": sorted(set(missing)),
            "deleted": [],
        }

    def reconcile(self, *, dry_run: bool = True, now: datetime | None = None) -> dict:
        report = self.scan(now=now)
        report["dry_run"] = dry_run
        if not dry_run:
            for key in report["orphans"]:
                self.storage.delete(key)
            report["deleted"] = list(report["orphans"])
        return report
