"""Service-isolated metadata and object backup/restore for Document service."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, Uuid, select

from app.common.audit import AuditEvent
from app.common.db import SessionLocal
from app.common.outbox import OutboxEvent
from app.common.storage import CHUNK_SIZE, StorageBackend, get_storage
from app.modules.grants.models import ClassDocumentGrant
from app.modules.library.models import Document
from app.modules.versions.models import DocumentVersion

DOCUMENT_BACKUP_SCHEMA = "lumi-document-backup-1"
_EXPORT_MODELS = (
    ("documents", Document),
    ("document_versions", DocumentVersion),
    ("class_document_grants", ClassDocumentGrant),
    ("outbox_events", OutboxEvent),
    ("audit_events", AuditEvent),
)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _serialize_val(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def _deserialize_val(column: Any, value: Any) -> Any:
    if value is None:
        return None
    col_type = column.type
    if isinstance(col_type, Uuid) or "UUID" in type(col_type).__name__.upper():
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    if isinstance(col_type, DateTime) or type(col_type).__name__ == "UTCDateTime":
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        dt = datetime.fromisoformat(str(value))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    enum_cls = getattr(col_type, "enum_class", None)
    if enum_cls is not None and not isinstance(value, enum_cls):
        return enum_cls(value)
    return value


def _validate_rel_path(rel_path: str) -> str:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
        or ".." in rel_path.split("/")
    ):
        raise ValueError(f"unsafe backup path: {rel_path!r}")
    return rel_path


class DocumentBackupService:
    """Self-contained Document DB + blob backup, verification, and restore."""

    def __init__(
        self,
        session_factory,
        storage: StorageBackend,
        *,
        backup_storage: StorageBackend | None = None,
    ):
        self.session_factory = session_factory
        self.storage = storage
        self.backup_storage = backup_storage

    def create_backup(
        self,
        destination_dir: str | Path,
        *,
        backup_id: uuid.UUID | str | None = None,
        dump_file: str | Path | None = None,
    ) -> dict[str, Any]:
        bid = str(uuid.UUID(str(backup_id))) if backup_id is not None else str(uuid.uuid4())
        target_root = Path(destination_dir) / bid
        target_root.mkdir(parents=True, exist_ok=True)
        files: list[dict[str, Any]] = []
        objects: list[dict[str, Any]] = []
        object_keys: set[str] = set()

        with self.session_factory() as session:
            for name, model in _EXPORT_MODELS:
                rows = session.scalars(select(model)).all()
                cols = [col.name for col in model.__table__.columns]
                serialized = [
                    {col: _serialize_val(getattr(row, col)) for col in cols} for row in rows
                ]
                rel = f"tables/{name}.json"
                payload = json.dumps(
                    serialized,
                    ensure_ascii=False,
                    sort_keys=True,
                    allow_nan=False,
                    indent=2,
                ).encode("utf-8")
                _atomic_write_bytes(target_root / rel, payload)
                files.append(
                    {
                        "path": rel,
                        "table": name,
                        "rows": len(serialized),
                        "size": len(payload),
                        "sha256": _sha256_bytes(payload),
                    }
                )
                if name == "document_versions":
                    for ver in rows:
                        if ver.storage_key:
                            object_keys.add(ver.storage_key)
                        if ver.canonical_storage_key:
                            object_keys.add(ver.canonical_storage_key)

        for key in sorted(object_keys):
            _validate_rel_path(key)
            stream = self.storage.open_stream(key)
            digest = hashlib.sha256()
            size = 0
            out_path = target_root / "objects" / key
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = out_path.with_name(f".{out_path.name}.{uuid.uuid4().hex}.tmp")
            try:
                with tmp_path.open("wb") as out:
                    while chunk := stream.read(CHUNK_SIZE):
                        digest.update(chunk)
                        out.write(chunk)
                        size += len(chunk)
                os.replace(tmp_path, out_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            sha = digest.hexdigest()
            rel = f"objects/{key}"
            objects.append({"key": key, "path": rel, "size": size, "sha256": sha})
            if self.backup_storage is not None:
                with out_path.open("rb") as backed:
                    self.backup_storage.save_file(
                        f"backups/document/{bid}/{rel}",
                        backed,
                        expected_sha256=sha,
                    )

        if dump_file is not None:
            src = Path(dump_file)
            if not src.is_file() or src.stat().st_size < 1:
                raise ValueError("dump_file must be a non-empty file")
            dump_bytes = src.read_bytes()
            rel = "database/document.dump"
            _atomic_write_bytes(target_root / rel, dump_bytes)
            files.append(
                {
                    "path": rel,
                    "size": len(dump_bytes),
                    "sha256": _sha256_bytes(dump_bytes),
                }
            )

        manifest = {
            "schema_version": DOCUMENT_BACKUP_SCHEMA,
            "backup_id": bid,
            "created_at": datetime.now(UTC).isoformat(),
            "files": files,
            "objects": objects,
            "contains_secrets": False,
        }
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2
        ).encode("utf-8")
        _atomic_write_bytes(target_root / "manifest.json", manifest_bytes)

        if self.backup_storage is not None:
            for entry in files:
                self.backup_storage.save_bytes(
                    f"backups/document/{bid}/{entry['path']}",
                    (target_root / entry["path"]).read_bytes(),
                    expected_sha256=entry["sha256"],
                )
            self.backup_storage.save_bytes(
                f"backups/document/{bid}/manifest.json", manifest_bytes
            )

        return manifest

    @staticmethod
    def verify_backup(backup_dir: str | Path) -> dict[str, Any]:
        root = Path(backup_dir)
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("backup manifest.json not found")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != DOCUMENT_BACKUP_SCHEMA:
            raise ValueError("unsupported Document backup manifest schema")
        uuid.UUID(str(manifest.get("backup_id")))
        resolved_root = root.resolve()

        seen_paths: set[str] = set()
        for entry in list(manifest.get("files", [])) + list(manifest.get("objects", [])):
            rel = _validate_rel_path(entry["path"])
            if rel in seen_paths:
                raise ValueError(f"duplicate backup entry: {rel}")
            seen_paths.add(rel)
            file_path = (root / rel).resolve()
            if not file_path.is_relative_to(resolved_root) or not file_path.is_file():
                raise ValueError(f"missing backup file: {rel}")
            data = file_path.read_bytes()
            if len(data) != int(entry["size"]) or _sha256_bytes(data) != entry["sha256"]:
                raise ValueError(f"backup checksum mismatch for {rel}")
        return manifest

    @classmethod
    def restore_backup(
        cls,
        backup_dir: str | Path,
        target_session_factory,
        target_storage: StorageBackend,
        *,
        confirm_backup_id: str,
    ) -> dict[str, Any]:
        manifest = cls.verify_backup(backup_dir)
        if str(uuid.UUID(str(confirm_backup_id))) != manifest["backup_id"]:
            raise ValueError("confirm_backup_id does not match backup manifest")
        root = Path(backup_dir)
        entries_by_table = {
            entry["table"]: entry["path"]
            for entry in manifest.get("files", [])
            if "table" in entry
        }

        restored_objects = 0
        for obj in manifest.get("objects", []):
            key = _validate_rel_path(obj["key"])
            rel = _validate_rel_path(obj["path"])
            with (root / rel).open("rb") as stream:
                target_storage.save_file(key, stream, expected_sha256=obj["sha256"])
            restored_objects += 1

        restored_tables: dict[str, int] = {}
        with target_session_factory() as session:
            for name, model in _EXPORT_MODELS:
                existing = session.scalar(select(model).limit(1))
                if existing is not None:
                    raise RuntimeError(
                        f"target Document database is not empty (existing row in {name})"
                    )
            for name, model in _EXPORT_MODELS:
                rel = entries_by_table.get(name)
                if rel is None:
                    restored_tables[name] = 0
                    continue
                rows = json.loads((root / rel).read_text(encoding="utf-8"))
                cols = model.__table__.columns
                for item in rows:
                    kwargs = {
                        col_name: _deserialize_val(cols[col_name], val)
                        for col_name, val in item.items()
                        if col_name in cols
                    }
                    session.add(model(**kwargs))
                session.flush()
                restored_tables[name] = len(rows)
            session.commit()

        return {
            "backup_id": manifest["backup_id"],
            "restored_objects": restored_objects,
            "restored_tables": restored_tables,
        }


def run_cli(
    argv: list[str] | None = None,
    *,
    session_factory=None,
    storage: StorageBackend | None = None,
) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="Document backup and recovery CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    create_cmd = sub.add_parser("create")
    create_cmd.add_argument("--dest", type=Path, required=True)
    create_cmd.add_argument("--dump-file", type=Path, default=None)

    verify_cmd = sub.add_parser("verify")
    verify_cmd.add_argument("--backup-dir", type=Path, required=True)

    restore_cmd = sub.add_parser("restore")
    restore_cmd.add_argument("--backup-dir", type=Path, required=True)
    restore_cmd.add_argument("--confirm-backup-id", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            return 0, DocumentBackupService(
                session_factory or SessionLocal, storage or get_storage()
            ).create_backup(args.dest, dump_file=args.dump_file)
        if args.command == "verify":
            return 0, DocumentBackupService.verify_backup(args.backup_dir)
        if args.command == "restore":
            return 0, DocumentBackupService.restore_backup(
                args.backup_dir,
                session_factory or SessionLocal,
                storage or get_storage(),
                confirm_backup_id=args.confirm_backup_id,
            )
        return 2, {"error": f"unknown command: {args.command}"}
    except (ValueError, RuntimeError, OSError) as exc:
        return 2, {"error": str(exc)}


def main() -> None:
    code, result = run_cli()
    print(json.dumps(result, sort_keys=True, default=str))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
