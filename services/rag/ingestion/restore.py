"""Metadata-only backup and artifact-verified recovery."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from pathlib import Path

from services.document.object_store import DocumentArtifactStore

from ..chunking.atomic_io import atomic_write_bytes
from ..indexing.embedding_store import load_generation
from ..indexing.rag_corpus import TextDocument, build_corpus, load_index_bundle

BACKUP_SCHEMA = "lumi-document-metadata-backup-1"


def _json_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _row(value: dict) -> dict:
    return {key: _json_value(item) for key, item in value.items()}


def _restore_row(value: dict) -> dict:
    return {
        key: datetime.fromisoformat(item)
        if key.endswith("_at") and isinstance(item, str)
        else item
        for key, item in value.items()
    }


class MetadataRecoveryService:
    def __init__(self, documents, indexing, storage):
        self.documents = documents
        self.indexing = indexing
        self.storage = storage

    def export(self, document_id: uuid.UUID | str) -> dict:
        document = self.documents.get_document(document_id)
        if document is None:
            raise ValueError("document not found")
        versions = self.documents.lineage_for_document(document_id)
        version_ids = [str(version["id"]) for version in versions]
        runs = self.indexing.lineage_for_versions(version_ids)
        generation_ids = sorted({run["generation_id"] for run in runs})
        generations = [
            generation
            for generation_id in generation_ids
            if (generation := self.indexing.get_generation(generation_id)) is not None
        ]
        return {
            "schema_version": BACKUP_SCHEMA,
            "document": _row(document),
            "versions": [_row(version) for version in versions],
            "deletion_job": (
                job if (job := self.documents.get_deletion_job(document_id)) else None
            ),
            "generations": [_row(generation) for generation in generations],
            "indexing_runs": [_row(run) for run in runs],
            "contains_source_content": False,
            "contains_secrets": False,
        }

    def write_backup(self, document_id: uuid.UUID | str, destination) -> dict:
        backup = self.export(document_id)
        payload = json.dumps(
            backup, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2
        ).encode()
        atomic_write_bytes(destination, payload)
        return backup

    def restore(self, backup: dict) -> dict:
        if backup.get("schema_version") != BACKUP_SCHEMA:
            raise ValueError("unsupported metadata backup")
        document = backup["document"]
        versions = backup["versions"]
        generations = backup["generations"]
        runs = backup["indexing_runs"]
        self.documents.restore_metadata(
            _restore_row(document),
            [_restore_row(version) for version in versions],
            _restore_row(backup["deletion_job"])
            if backup.get("deletion_job")
            else None,
        )
        try:
            self.indexing.restore_metadata(
                [_restore_row(generation) for generation in generations],
                [_restore_row(run) for run in runs],
            )
        except Exception:
            self.documents.delete_metadata(document["id"])
            raise
        missing = []
        for version in versions:
            key = version.get("canonical_manifest_key")
            if key and not self.storage.head(key):
                missing.append(key)
        if missing and document.get("active_version_id") is not None:
            self.documents.clear_active_version(document["id"])
        return {
            "document_id": document["id"],
            "versions": len(versions),
            "indexing_runs": len(runs),
            "missing_artifacts": sorted(missing),
            "active_version_cleared": bool(
                missing and backup["document"].get("active_version_id")
            ),
        }


class QdrantRecoveryService:
    def __init__(self, documents, indexing, storage, qdrant_index, encoder, work_root):
        self.documents = documents
        self.indexing = indexing
        self.storage = storage
        self.qdrant_index = qdrant_index
        self.encoder = encoder
        self.work_root = Path(work_root)

    def rebuild_from_canonical(self, *, generation_id=None) -> dict:
        generation_id = uuid.UUID(str(generation_id)) if generation_id else None
        started = time.perf_counter()
        points = 0
        runs = 0
        collections = set()
        semantic_quality = True
        artifacts = DocumentArtifactStore(self.storage)
        active_versions = {}
        for version in self.documents.artifact_references():
            if generation_id and version["generation_id"] != generation_id:
                continue
            document = self.documents.get_document(version["document_id"])
            if document and document["active_version_id"] == version["id"]:
                active_versions[str(version["id"])] = version
        active_version_count = len(active_versions)
        for run in self.indexing.artifact_references():
            if generation_id and run["generation_id"] != generation_id:
                continue
            if run.get("status") != "VERIFIED":
                continue
            version = self.documents.get_version(run["document_version_id"])
            if version is None or version["status"] == "DELETED":
                continue
            if version["canonical_sha256"] != run["canonical_sha256"]:
                raise RuntimeError("indexing run and canonical lineage differ")
            if (
                str(version["id"]) in active_versions
                and version["indexing_run_id"] == run["id"]
                and version["generation_id"] != run["generation_id"]
            ):
                raise RuntimeError("active publication and indexing lineage differ")
            generation = self.indexing.get_generation(run["generation_id"])
            if generation is None:
                raise RuntimeError("indexing generation is missing after restore")
            semantic_quality = semantic_quality and bool(
                generation["configuration"].get("semantic_quality", False)
            )
            _, text = artifacts.download_canonical(
                version["canonical_manifest_key"],
                self.work_root / "canonical" / uuid.uuid4().hex,
                expected_manifest_sha256=version["canonical_manifest_sha256"],
            )
            identity = run["indexing_identity"]
            directory = self.work_root / "corpus" / uuid.uuid4().hex
            build_corpus(
                [TextDocument(str(version["id"]), text)],
                directory,
                encoder=self.encoder,
                max_tokens=identity["chunking"]["max_tokens"],
                batch_size=identity["embedding"]["batch_size"],
            )
            manifest_path = directory / "manifest.json"
            manifest = json.loads(manifest_path.read_text("utf-8"))
            manifest.update(
                {
                    "document_version_id": str(version["id"]),
                    "canonical_sha256": version["canonical_sha256"],
                    "generation_id": str(run["generation_id"]),
                    "indexing_run_id": str(run["id"]),
                    "indexing_identity": identity,
                    "indexing_identity_hash": run["indexing_identity_hash"],
                    "recovery_attempt_id": uuid.uuid4().hex,
                }
            )
            atomic_write_bytes(
                manifest_path,
                json.dumps(manifest, sort_keys=True, allow_nan=False).encode(),
            )
            uploaded = self.qdrant_index.upload(
                directory, generation_id=run["generation_id"]
            )
            bundle = load_index_bundle(directory)
            rows, vectors, _, _ = load_generation(bundle["generation_dir"])
            backend = self.qdrant_index.backend(
                generation_id=run["generation_id"],
                encoder_profile_id=uploaded["profile_id"],
            )
            matches = backend.search(
                vectors[0],
                document_version_ids=[str(version["id"])],
                limit=len(rows),
            )
            if {row["chunk_id"] for row in rows} != {
                chunk_id for chunk_id, _ in matches
            }:
                raise RuntimeError(
                    "restored Qdrant retrieval differs from recovered corpus"
                )
            if version["indexing_run_id"] == run["id"]:
                active_versions.pop(str(version["id"]), None)
            points += uploaded["points"]
            runs += 1
            collections.add(uploaded["collection"])
        if active_versions:
            raise RuntimeError(
                "an active publication lacks verified restored retrieval"
            )
        return {
            "runs": runs,
            "points": points,
            "active_versions": active_version_count,
            "retrieval_verified_runs": runs,
            "collections": sorted(collections),
            "seconds": time.perf_counter() - started,
            "semantic_quality": semantic_quality and runs > 0,
        }
