"""Service-isolated artifact reconciler for Document DB and Document storage only."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.common.db import SessionLocal
from app.common.storage import LocalVolumeStorage, StorageBackend, get_storage
from app.modules.library.models import Document
from app.modules.versions.models import DocumentVersion

_ACTIVE_IN_FLIGHT_STATUSES = frozenset({"PENDING", "PROCESSING"})


def _ensure_utc_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.timestamp()
    return None


class DocumentArtifactReconciler:
    """Two-pass, 24h-grace, dry-run-default reconciler scoped strictly to Document."""

    def __init__(
        self,
        session_factory,
        storage: StorageBackend,
        *,
        grace_seconds: float = 86400.0,
        now_fn: Callable[[], float] | None = None,
    ):
        if grace_seconds < 0:
            raise ValueError("grace_seconds must be non-negative")
        self.session_factory = session_factory
        self.storage = storage
        self.grace_seconds = float(grace_seconds)
        self._now = now_fn or time.time

    def _referenced_keys(self) -> set[str]:
        keys: set[str] = set()
        with self.session_factory() as session:
            rows = session.execute(
                select(DocumentVersion, Document.deleted_at).join(
                    Document, DocumentVersion.document_id == Document.id
                )
            ).all()
            for version, deleted_at in rows:
                if (
                    deleted_at is None
                    or version.processing_status in _ACTIVE_IN_FLIGHT_STATUSES
                ):
                    if version.storage_key:
                        keys.add(version.storage_key)
                    if version.canonical_storage_key:
                        keys.add(version.canonical_storage_key)
        return keys

    def _list_storage_items(self) -> list[dict[str, Any]]:
        if hasattr(self.storage, "list_objects"):
            return [
                {
                    "key": item["Key"],
                    "last_modified": _ensure_utc_timestamp(item.get("LastModified")),
                }
                for item in self.storage.list_objects()
                if isinstance(item.get("Key"), str)
            ]
        if isinstance(self.storage, LocalVolumeStorage) or hasattr(self.storage, "root"):
            root = Path(self.storage.root).resolve()
            if not root.exists():
                return []
            items: list[dict[str, Any]] = []
            for path in root.rglob("*"):
                if path.is_file():
                    rel = path.relative_to(root).as_posix()
                    items.append({"key": rel, "last_modified": path.stat().st_mtime})
            return items
        raise TypeError("storage backend does not support object enumeration")

    def scan(self) -> dict[str, Any]:
        now = float(self._now())
        referenced = self._referenced_keys()
        stored = self._list_storage_items()
        stored_by_key = {item["key"]: item for item in stored}

        missing = [
            key
            for key in sorted(referenced)
            if key not in stored_by_key and not self.storage.exists(key)
        ]
        orphans = sorted(
            (item for item in stored if item["key"] not in referenced),
            key=lambda item: item["key"],
        )
        return {
            "scanned_at": now,
            "missing_artifacts": missing,
            "orphan_items": orphans,
        }

    def reconcile(
        self,
        *,
        dry_run: bool = True,
        seen_orphans: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        seen = seen_orphans if seen_orphans is not None else {}
        report = self.scan()
        now = float(report["scanned_at"])

        active_keys = {item["key"] for item in report["orphan_items"]}
        for key in list(seen):
            if key not in active_keys:
                seen.pop(key, None)

        eligible: list[str] = []
        for item in report["orphan_items"]:
            key = item["key"]
            first_seen = seen.setdefault(key, now)
            pass_age = now - first_seen
            last_mod = item.get("last_modified")
            object_old_enough = True if last_mod is None else (now - last_mod) >= self.grace_seconds
            if pass_age >= self.grace_seconds and object_old_enough:
                eligible.append(key)

        deleted: list[str] = []
        if not dry_run and eligible:
            # Re-check DB references right before deleting to avoid racing an upload.
            fresh_referenced = self._referenced_keys()
            for key in eligible:
                if key in fresh_referenced:
                    seen.pop(key, None)
                    continue
                self.storage.delete(key)
                seen.pop(key, None)
                deleted.append(key)

        return {
            "dry_run": bool(dry_run),
            "grace_seconds": self.grace_seconds,
            "missing_artifacts": report["missing_artifacts"],
            "orphan_keys": [item["key"] for item in report["orphan_items"]],
            "eligible_keys": eligible,
            "deleted_keys": deleted,
        }


def _load_seen(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                str(k): float(v)
                for k, v in raw.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
    except (OSError, ValueError):
        pass
    return {}


def _save_seen(path: Path | None, seen: dict[str, float]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen, sort_keys=True, indent=2), encoding="utf-8")


def run_cli(
    argv: list[str] | None = None,
    *,
    session_factory=None,
    storage: StorageBackend | None = None,
) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(
        description="Reconcile Document DB metadata and Document object storage."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete eligible orphan objects after 2 passes and grace.",
    )
    parser.add_argument("--grace-seconds", type=float, default=86400.0)
    parser.add_argument("--state-file", type=Path, default=None)
    args = parser.parse_args(argv)

    seen = _load_seen(args.state_file)
    reconciler = DocumentArtifactReconciler(
        session_factory or SessionLocal,
        storage or get_storage(),
        grace_seconds=args.grace_seconds,
    )
    result = reconciler.reconcile(dry_run=not args.apply, seen_orphans=seen)
    _save_seen(args.state_file, seen)
    return (1 if result["missing_artifacts"] else 0), result


def main() -> None:
    code, result = run_cli()
    print(json.dumps(result, sort_keys=True, default=str))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
