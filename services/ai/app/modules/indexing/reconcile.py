"""Service-isolated artifact reconciler for AI S3 bundles and Qdrant collections."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from rag.storage.s3 import S3Storage
from rag.worker.secret_loader import runtime_secret
from sqlalchemy import select

from app.common.db import Database
from app.config import Settings
from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)

_LUMI_COLLECTION_RE = re.compile(r"^lumi_([0-9a-f]{32})$")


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


class AiArtifactReconciler:
    """Two-pass, grace-protected reconciler scoped strictly to AI DB, S3, and Qdrant."""

    def __init__(
        self,
        database: Database,
        *,
        storage: S3Storage | None = None,
        qdrant_index: QdrantCorpusIndex | None = None,
        prefix: str = "ai/corpora",
        grace_seconds: float = 86400.0,
        now_fn: Callable[[], float] | None = None,
    ):
        if grace_seconds < 0:
            raise ValueError("grace_seconds must be non-negative")
        self.database = database
        self.storage = storage
        self.qdrant_index = qdrant_index
        self.prefix = prefix.strip("/")
        self.grace_seconds = float(grace_seconds)
        self._now = now_fn or time.time

    def _collect_db_state(self, now: float) -> dict[str, Any]:
        active_prefixes: set[str] = set()
        in_flight_prefixes: set[str] = set()
        required_manifests: set[str] = set()
        generations_by_collection: dict[str, dict[str, Any]] = {}
        served_collections: set[str] = set()
        deleted_versions: dict[str, set[str]] = {}
        ready_versions: set[str] = set()

        with self.database.SessionLocal() as session:
            generations = session.scalars(select(RetrievalGeneration)).all()
            for gen in generations:
                col = collection_name(gen.id)
                status = (
                    gen.status.value
                    if isinstance(gen.status, GenerationStatus)
                    else str(gen.status)
                )
                generations_by_collection[col] = {
                    "generation_id": str(gen.id),
                    "status": status,
                    "retired_at": _ensure_utc_timestamp(gen.updated_at or gen.created_at),
                }

            runs = session.scalars(select(DocumentIndexingRun)).all()
            for run in runs:
                status = (
                    run.status.value
                    if isinstance(run.status, IndexingRunStatus)
                    else str(run.status)
                )
                if status == IndexingRunStatus.DELETED.value:
                    deleted_versions.setdefault(str(run.generation_id), set()).add(
                        str(run.document_version_id)
                    )
                    continue
                if run.artifact_prefix:
                    active_prefixes.add(run.artifact_prefix.strip("/"))
                if run.manifest_key:
                    manifest_key = run.manifest_key.strip("/")
                    if "/" in manifest_key:
                        active_prefixes.add(manifest_key.rsplit("/", 1)[0])
                    if status == IndexingRunStatus.VERIFIED.value:
                        required_manifests.add(manifest_key)
                if status == IndexingRunStatus.RUNNING.value:
                    lease_ts = _ensure_utc_timestamp(run.lease_expires_at)
                    if lease_ts is None or lease_ts >= now - self.grace_seconds:
                        in_flight_prefixes.add(
                            f"{self.prefix}/{run.generation_id}/{run.document_version_id}"
                        )

            versions = session.scalars(select(IndexedDocumentVersion)).all()
            run_generation = {run.id: run.generation_id for run in runs}
            for ver in versions:
                if ver.status == IndexStatus.READY:
                    ready_versions.add(str(ver.document_version_id))
                    served_gen = run_generation.get(ver.indexing_run_id)
                    if served_gen is not None:
                        # A RETIRED generation still serving a version keeps its collection.
                        served_collections.add(collection_name(served_gen))
                if (
                    ver.status == IndexStatus.READY
                    and ver.storage_backend == "s3"
                    and ver.artifact_manifest_key
                ):
                    manifest_key = ver.artifact_manifest_key.strip("/")
                    required_manifests.add(manifest_key)
                    if "/" in manifest_key:
                        active_prefixes.add(manifest_key.rsplit("/", 1)[0])

        return {
            "active_prefixes": active_prefixes,
            "in_flight_prefixes": in_flight_prefixes,
            "required_manifests": required_manifests,
            "generations_by_collection": generations_by_collection,
            "served_collections": served_collections,
            "deleted_versions": {
                gid: vids - ready_versions for gid, vids in deleted_versions.items()
            },
        }

    def _is_referenced_s3_key(self, key: str, state: dict[str, Any]) -> bool:
        for prefix in state["active_prefixes"]:
            if prefix and (key == prefix or key.startswith(prefix + "/")):
                return True
        for prefix in state["in_flight_prefixes"]:
            if prefix and key.startswith(prefix + "/"):
                return True
        return False

    def _qdrant_collections(self) -> list[str]:
        if self.qdrant_index is None:
            return []
        response = self.qdrant_index.client.get_collections()
        collections = getattr(response, "collections", ()) or ()
        names: list[str] = []
        for item in collections:
            name = getattr(item, "name", None)
            if isinstance(name, str) and _LUMI_COLLECTION_RE.fullmatch(name):
                names.append(name)
        return sorted(names)

    def scan(self) -> dict[str, Any]:
        now = float(self._now())
        state = self._collect_db_state(now)

        missing_artifacts: list[str] = []
        orphan_s3_items: list[dict[str, Any]] = []
        if self.storage is not None:
            s3_items = self.storage.list(self.prefix) if self.prefix else self.storage.list()
            present_keys: dict[str, dict[str, Any]] = {}
            for item in s3_items:
                key = item.get("Key")
                if isinstance(key, str):
                    present_keys[key] = item
                    if not self._is_referenced_s3_key(key, state):
                        orphan_s3_items.append(
                            {
                                "key": key,
                                "last_modified": _ensure_utc_timestamp(
                                    item.get("LastModified")
                                ),
                            }
                        )
            for manifest_key in sorted(state["required_manifests"]):
                if manifest_key not in present_keys and self.storage.head(manifest_key) is None:
                    missing_artifacts.append(manifest_key)

        orphan_qdrant: list[dict[str, Any]] = []
        for col_name in self._qdrant_collections():
            gen_info = state["generations_by_collection"].get(col_name)
            if gen_info is None:
                orphan_qdrant.append(
                    {
                        "collection": col_name,
                        "reason": "UNKNOWN_GENERATION",
                        "retired_at": None,
                    }
                )
            elif (
                gen_info["status"] == GenerationStatus.RETIRED.value
                and col_name not in state["served_collections"]
            ):
                orphan_qdrant.append(
                    {
                        "collection": col_name,
                        "reason": "RETIRED_GENERATION",
                        "generation_id": gen_info["generation_id"],
                        "retired_at": gen_info["retired_at"],
                    }
                )

        # Points of deleted versions (e.g. a version deleted while its build was
        # upserting) are found per generation and dropped on reconcile.
        present = set(self._qdrant_collections())
        orphan_points = sorted(
            (gid, vid)
            for gid, vids in state["deleted_versions"].items()
            if collection_name(gid) in present
            for vid in vids
        )
        orphan_s3_items.sort(key=lambda item: item["key"])
        orphan_qdrant.sort(key=lambda item: item["collection"])
        return {
            "orphan_version_points": orphan_points,
            "scanned_at": now,
            "missing_artifacts": missing_artifacts,
            "orphan_s3_items": orphan_s3_items,
            "orphan_qdrant_collections": orphan_qdrant,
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

        active_orphan_tokens = {
            *(f"s3:{item['key']}" for item in report["orphan_s3_items"]),
            *(
                f"qdrant:{item['collection']}"
                for item in report["orphan_qdrant_collections"]
            ),
        }
        for token in list(seen):
            if token not in active_orphan_tokens:
                seen.pop(token, None)

        eligible_s3_keys: list[str] = []
        for item in report["orphan_s3_items"]:
            key = item["key"]
            token = f"s3:{key}"
            first_seen = seen.setdefault(token, now)
            pass_age = now - first_seen
            last_mod = item.get("last_modified")
            object_old_enough = True if last_mod is None else (now - last_mod) >= self.grace_seconds
            if pass_age >= self.grace_seconds and object_old_enough:
                eligible_s3_keys.append(key)

        eligible_qdrant: list[str] = []
        for item in report["orphan_qdrant_collections"]:
            col_name = item["collection"]
            token = f"qdrant:{col_name}"
            first_seen = seen.setdefault(token, now)
            pass_age = now - first_seen
            retired_at = item.get("retired_at")
            retired_old_enough = (
                True if retired_at is None else (now - retired_at) >= self.grace_seconds
            )
            if pass_age >= self.grace_seconds and retired_old_enough:
                eligible_qdrant.append(col_name)

        deleted_s3_keys: list[str] = []
        deleted_qdrant: list[str] = []
        if not dry_run:
            # Re-read DB references right before each destructive delete (race guard).
            fresh_state = self._collect_db_state(float(self._now()))
            if self.storage is not None and not self.storage.read_only:
                for key in eligible_s3_keys:
                    if self._is_referenced_s3_key(key, fresh_state):
                        seen.pop(f"s3:{key}", None)
                        continue
                    self.storage.delete(key)
                    seen.pop(f"s3:{key}", None)
                    deleted_s3_keys.append(key)

            if self.qdrant_index is not None:
                for col_name in eligible_qdrant:
                    gen_info = fresh_state["generations_by_collection"].get(col_name)
                    if (
                        gen_info is not None
                        and gen_info["status"] != GenerationStatus.RETIRED.value
                    ) or col_name in fresh_state["served_collections"]:
                        seen.pop(f"qdrant:{col_name}", None)
                        continue
                    retired_at = gen_info.get("retired_at") if gen_info is not None else None
                    if retired_at is not None and (float(self._now()) - retired_at) < self.grace_seconds:
                        continue
                    self.qdrant_index.client.delete_collection(collection_name=col_name)
                    seen.pop(f"qdrant:{col_name}", None)
                    deleted_qdrant.append(col_name)

        deleted_version_points = 0
        if not dry_run and self.qdrant_index is not None and report["orphan_version_points"]:
            fresh_state = self._collect_db_state(float(self._now()))
            for gid, vid in report["orphan_version_points"]:
                if vid not in fresh_state["deleted_versions"].get(gid, set()):
                    continue
                deleted_version_points += int(
                    self.qdrant_index.delete_version(
                        generation_id=gid, document_version_id=vid
                    )
                    or 0
                )

        return {
            "dry_run": bool(dry_run),
            "orphan_version_points": len(report["orphan_version_points"]),
            "deleted_version_points": deleted_version_points,
            "grace_seconds": self.grace_seconds,
            "missing_artifacts": report["missing_artifacts"],
            "orphan_s3_keys": [item["key"] for item in report["orphan_s3_items"]],
            "orphan_qdrant_collections": [
                item["collection"] for item in report["orphan_qdrant_collections"]
            ],
            "eligible_s3_keys": eligible_s3_keys,
            "eligible_qdrant_collections": eligible_qdrant,
            "deleted_s3_keys": deleted_s3_keys,
            "deleted_qdrant_collections": deleted_qdrant,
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


def _build_storage_and_qdrant(settings: Settings):
    storage = None
    if settings.ai_storage_mode == "s3" and settings.ai_s3_bucket:
        access_key = (
            settings.ai_s3_access_key.get_secret_value()
            if settings.ai_s3_access_key is not None
            else runtime_secret("AI_S3_ACCESS_KEY")
        )
        secret_key = (
            settings.ai_s3_secret_key.get_secret_value()
            if settings.ai_s3_secret_key is not None
            else runtime_secret("AI_S3_SECRET_KEY")
        )
        storage = S3Storage(
            settings.ai_s3_bucket,
            endpoint_url=(
                str(settings.ai_s3_endpoint_url)
                if settings.ai_s3_endpoint_url is not None
                else None
            ),
            access_key_id=access_key,
            secret_access_key=secret_key,
            region_name=settings.ai_s3_region,
            capabilities={"read", "delete", "list"},
        )
    qdrant_index = None
    if settings.ai_qdrant_url:
        from qdrant_client import QdrantClient

        qkey = (
            settings.ai_qdrant_api_key.get_secret_value()
            if settings.ai_qdrant_api_key is not None
            else runtime_secret("AI_QDRANT_API_KEY")
        )
        client = QdrantClient(
            url=settings.ai_qdrant_url,
            api_key=qkey,
            timeout=settings.ai_qdrant_timeout_seconds,
            check_compatibility=False,
        )
        qdrant_index = QdrantCorpusIndex(client)
    return storage, qdrant_index


def run_cli(
    argv: list[str] | None = None,
    *,
    database: Database | None = None,
    storage: S3Storage | None = None,
    qdrant_index: QdrantCorpusIndex | None = None,
) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(
        description="Reconcile AI service indexing runs, S3 bundles, and Qdrant collections."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete eligible orphan S3 objects and Qdrant collections after 2 passes and grace.",
    )
    parser.add_argument("--grace-seconds", type=float, default=86400.0)
    parser.add_argument("--state-file", type=Path, default=None)
    args = parser.parse_args(argv)

    seen = _load_seen(args.state_file)
    own_db = False
    if database is None:
        settings = Settings()
        database = Database(settings)
        own_db = True
        if storage is None and qdrant_index is None:
            storage, qdrant_index = _build_storage_and_qdrant(settings)
    try:
        reconciler = AiArtifactReconciler(
            database,
            storage=storage,
            qdrant_index=qdrant_index,
            grace_seconds=args.grace_seconds,
        )
        result = reconciler.reconcile(dry_run=not args.apply, seen_orphans=seen)
        _save_seen(args.state_file, seen)
        exit_code = 1 if result["missing_artifacts"] else 0
        return exit_code, result
    finally:
        if own_db:
            database.close()


def main() -> None:
    code, result = run_cli()
    print(json.dumps(result, sort_keys=True, default=str))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
