"""Service-isolated metadata backup, verification, and restore for AI service.

Exports control-plane, configuration, and provenance metadata with SHA-256 checksums.
Derived vector bundles remain rebuildable from Document canonical artifacts, and
private conversation/message rows are excluded from control-plane backups.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from rag.chunking.atomic_io import atomic_write_bytes
from rag.storage.s3 import S3Storage
from sqlalchemy import DateTime, Uuid, select

from app.common.db import Database
from app.config import Settings
from app.modules.indexing.models import (
    DocumentIndexingRun,
    IndexedDocumentVersion,
    RetrievalGeneration,
)
from app.modules.tutor.models import TutorConfigRow
from app.runtime.models import GenerationProvenance

AI_BACKUP_SCHEMA = "lumi-ai-metadata-backup-1"
_EXPORT_MODELS = (
    ("retrieval_generations", RetrievalGeneration),
    ("document_indexing_runs", DocumentIndexingRun),
    ("indexed_document_versions", IndexedDocumentVersion),
    ("tutor_configs", TutorConfigRow),
    ("generation_provenance", GenerationProvenance),
)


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
    if isinstance(col_type, DateTime):
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        dt = datetime.fromisoformat(str(value))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    enum_cls = getattr(col_type, "enum_class", None)
    if enum_cls is not None and not isinstance(value, enum_cls):
        return enum_cls(value)
    return value


def _dump_model_rows(session: Any, model: type) -> list[dict[str, Any]]:
    rows = session.scalars(select(model)).all()
    cols = [col.name for col in model.__table__.columns]
    return [{col: _serialize_val(getattr(row, col)) for col in cols} for row in rows]


def _validate_rel_path(rel_path: str) -> str:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
        or ".." in rel_path.split("/")
    ):
        raise ValueError(f"unsafe backup file path: {rel_path!r}")
    return rel_path


class AiMetadataBackupService:
    """Create, verify, and restore SHA-256-checksummed AI metadata backups."""

    def __init__(self, database: Database, *, backup_storage: S3Storage | None = None):
        self.database = database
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

        with self.database.SessionLocal() as session:
            for name, model in _EXPORT_MODELS:
                rows = _dump_model_rows(session, model)
                rel = f"tables/{name}.json"
                payload = json.dumps(
                    rows, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2
                ).encode("utf-8")
                out_path = target_root / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(out_path, payload)
                files.append(
                    {
                        "path": rel,
                        "table": name,
                        "rows": len(rows),
                        "size": len(payload),
                        "sha256": _sha256_bytes(payload),
                    }
                )

        if dump_file is not None:
            src = Path(dump_file)
            if not src.is_file() or src.stat().st_size < 1:
                raise ValueError("dump_file must be a non-empty file")
            dump_bytes = src.read_bytes()
            rel = "database/ai.dump"
            out_path = target_root / rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(out_path, dump_bytes)
            files.append(
                {
                    "path": rel,
                    "size": len(dump_bytes),
                    "sha256": _sha256_bytes(dump_bytes),
                }
            )

        manifest = {
            "schema_version": AI_BACKUP_SCHEMA,
            "backup_id": bid,
            "created_at": datetime.now(UTC).isoformat(),
            "files": files,
            "contains_secrets": False,
            "contains_source_content": False,
            "index_artifacts_rebuildable_from": "document",
        }
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2
        ).encode("utf-8")
        atomic_write_bytes(target_root / "manifest.json", manifest_bytes)

        if self.backup_storage is not None:
            for entry in files:
                self.backup_storage.put_bytes(
                    f"backups/ai/{bid}/{entry['path']}",
                    (target_root / entry["path"]).read_bytes(),
                )
            self.backup_storage.put_bytes(
                f"backups/ai/{bid}/manifest.json",
                manifest_bytes,
                content_type="application/json",
            )

        return manifest

    @staticmethod
    def verify_backup(backup_dir: str | Path) -> dict[str, Any]:
        root = Path(backup_dir)
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("backup manifest.json not found")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != AI_BACKUP_SCHEMA:
            raise ValueError("unsupported AI backup manifest schema")
        uuid.UUID(str(manifest.get("backup_id")))
        seen_paths: set[str] = set()
        for entry in manifest.get("files", []):
            rel = _validate_rel_path(entry["path"])
            if rel in seen_paths:
                raise ValueError(f"duplicate file entry in manifest: {rel}")
            seen_paths.add(rel)
            file_path = (root / rel).resolve()
            if not file_path.is_relative_to(root.resolve()) or not file_path.is_file():
                raise ValueError(f"missing backup file: {rel}")
            data = file_path.read_bytes()
            if len(data) != int(entry["size"]) or _sha256_bytes(data) != entry["sha256"]:
                raise ValueError(f"backup checksum mismatch for {rel}")
        return manifest

    @classmethod
    def restore_metadata(
        cls,
        backup_dir: str | Path,
        target_database: Database,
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

        restored_counts: dict[str, int] = {}
        with target_database.SessionLocal.begin() as session:
            for name, model in _EXPORT_MODELS:
                existing = session.scalar(select(model).limit(1))
                if existing is not None:
                    raise RuntimeError(
                        f"target AI database is not empty (existing row in {name})"
                    )
            for name, model in _EXPORT_MODELS:
                rel = entries_by_table.get(name)
                if rel is None:
                    restored_counts[name] = 0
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
                restored_counts[name] = len(rows)

        return {
            "backup_id": manifest["backup_id"],
            "restored": restored_counts,
        }


def run_cli(
    argv: list[str] | None = None, *, database: Database | None = None
) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="AI metadata backup and recovery CLI.")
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
    own_db = False
    if database is None and args.command in {"create", "restore"}:
        database = Database(Settings())
        own_db = True
    try:
        if args.command == "create":
            return 0, AiMetadataBackupService(database).create_backup(
                args.dest, dump_file=args.dump_file
            )
        if args.command == "verify":
            return 0, AiMetadataBackupService.verify_backup(args.backup_dir)
        if args.command == "restore":
            return 0, AiMetadataBackupService.restore_metadata(
                args.backup_dir, database, confirm_backup_id=args.confirm_backup_id
            )
        return 2, {"error": f"unknown command: {args.command}"}
    except (ValueError, RuntimeError, OSError) as exc:
        return 2, {"error": str(exc)}
    finally:
        if own_db and database is not None:
            database.close()


def main() -> None:
    code, result = run_cli()
    print(json.dumps(result, sort_keys=True, default=str))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
