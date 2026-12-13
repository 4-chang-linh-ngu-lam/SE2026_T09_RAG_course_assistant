"""Checksummed object and database-file backups in a separate S3 bucket."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes

BACKUP_SCHEMA = "lumi-rag-system-backup-1"
DATABASE_FILES = {
    "document_data": "document_data.dump",
    "rag_data": "rag_data.dump",
}


def _backup_id(value: uuid.UUID | str) -> str:
    return str(uuid.UUID(str(value)))


def _checksum_head(head, expected: str | None) -> None:
    if expected is not None and head.sha256 != expected:
        raise RuntimeError("backup object checksum mismatch")


def _located_key(location, key: str) -> str:
    return f"{location.key_prefix}/{key}"


class SystemBackupService:
    def __init__(self, source, backup_bucket):
        self.source = source
        self.backup_bucket = backup_bucket

    def _location(self, backup_id: uuid.UUID | str):
        from ..storage.s3 import S3Storage

        return S3Storage(
            self.backup_bucket.bucket,
            client=self.backup_bucket.client,
            key_prefix=f"backups/{_backup_id(backup_id)}",
        )

    def create(self, database_files: dict[str, Path], *, backup_id=None) -> dict:
        backup_id = _backup_id(backup_id or uuid.uuid4())
        destination = self._location(backup_id)
        objects = []
        for prefix in ("documents/", "ai/corpora/"):
            for item in self.source.list(prefix):
                key = item["Key"]
                expected = self.source.head(key)
                if expected is None or not expected.sha256:
                    raise RuntimeError("source artifact lacks an attested SHA-256")
                body = self.source.open(key)
                try:
                    stored = destination.put_stream(
                        _located_key(destination, f"objects/{key}"), body
                    )
                finally:
                    close = getattr(body, "close", None)
                    if callable(close):
                        close()
                _checksum_head(stored, expected.sha256)
                objects.append(
                    {
                        "key": key,
                        "size": expected.size,
                        "sha256": expected.sha256,
                    }
                )
        databases = []
        for schema, filename in DATABASE_FILES.items():
            path = Path(database_files[schema])
            if not path.is_file() or path.stat().st_size < 1:
                raise ValueError("database dump must be a nonempty file")
            with path.open("rb") as stream:
                stored = destination.put_stream(
                    _located_key(destination, f"database/{filename}"), stream
                )
            databases.append(
                {
                    "schema": schema,
                    "file": filename,
                    "size": stored.size,
                    "sha256": stored.sha256,
                }
            )
        manifest = {
            "schema_version": BACKUP_SCHEMA,
            "backup_id": backup_id,
            "created_at": datetime.now(UTC).isoformat(),
            "objects": objects,
            "databases": databases,
            "contains_secrets": False,
        }
        destination.put_bytes(
            _located_key(destination, "manifest.json"),
            json.dumps(manifest, sort_keys=True, allow_nan=False).encode(),
            content_type="application/json",
        )
        return manifest

    def manifest(self, backup_id: uuid.UUID | str) -> dict:
        backup_id = _backup_id(backup_id)
        location = self._location(backup_id)
        value = json.loads(location.read_bytes(_located_key(location, "manifest.json")))
        if (
            value.get("schema_version") != BACKUP_SCHEMA
            or value.get("backup_id") != backup_id
        ):
            raise ValueError("backup manifest identity or schema is invalid")
        keys = [item["key"] for item in value["objects"]]
        if len(keys) != len(set(keys)) or any(
            key.startswith(("/", "backups/")) or ".." in key.split("/") for key in keys
        ):
            raise ValueError("backup manifest contains unsafe object keys")
        if {item["schema"] for item in value["databases"]} != set(DATABASE_FILES):
            raise ValueError("backup must contain Document and AI database dumps")
        return value

    def download_databases(
        self, backup_id: uuid.UUID | str, directory: str | Path
    ) -> dict[str, Path]:
        manifest = self.manifest(backup_id)
        location = self._location(backup_id)
        directory = Path(directory)
        paths = {}
        for item in manifest["databases"]:
            path = directory / DATABASE_FILES[item["schema"]]
            payload = location.read_bytes(
                _located_key(location, f"database/{item['file']}"),
                expected_sha256=item["sha256"],
            )
            atomic_write_bytes(path, payload)
            paths[item["schema"]] = path
        return paths

    def restore_objects(self, backup_id: uuid.UUID | str, target) -> dict:
        manifest = self.manifest(backup_id)
        location = self._location(backup_id)
        total_bytes = 0
        for item in manifest["objects"]:
            body = location.open(_located_key(location, f"objects/{item['key']}"))
            try:
                stored = target.put_stream(item["key"], body)
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()
            _checksum_head(stored, item["sha256"])
            total_bytes += stored.size
        return {
            "objects": len(manifest["objects"]),
            "bytes": total_bytes,
        }
