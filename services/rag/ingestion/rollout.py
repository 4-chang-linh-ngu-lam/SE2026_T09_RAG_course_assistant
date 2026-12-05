"""Guarded shadow indexing, canary, generation switch and rollback."""

from __future__ import annotations

import uuid
from pathlib import Path

from ..contracts.indexing import IndexingKey
from ..indexing.artifact_store import ArtifactReference
from ..indexing.embedding_store import load_generation, profile_id
from ..indexing.rag_corpus import TextDocument


class GenerationRolloutService:
    def __init__(
        self,
        documents,
        indexing,
        artifacts,
        indexer,
        qdrant_index,
        encoder,
        work_root,
    ):
        self.documents = documents
        self.indexing = indexing
        self.artifacts = artifacts
        self.indexer = indexer
        self.qdrant_index = qdrant_index
        self.encoder = encoder
        self.work_root = Path(work_root)

    def _active_versions(self, generation_id, document_ids=None) -> list[dict]:
        generation_id = uuid.UUID(str(generation_id))
        selected = {str(value) for value in document_ids} if document_ids else None
        versions = []
        for version in self.documents.artifact_references():
            document = self.documents.get_document(version["document_id"])
            source_runs = self.indexing.lineage_for_versions([str(version["id"])])
            in_source = any(
                run["generation_id"] == generation_id and run["status"] == "VERIFIED"
                for run in source_runs
            )
            if (
                document
                and document["active_version_id"] == version["id"]
                and in_source
                and (selected is None or str(version["id"]) in selected)
            ):
                versions.append(version)
        if selected is not None and len(versions) != len(selected):
            raise ValueError(
                "canary document set is not active in the source generation"
            )
        if not versions:
            raise ValueError("source generation has no active document versions")
        return sorted(versions, key=lambda value: str(value["id"]))

    def _source_run(self, version) -> dict:
        runs = self.indexing.lineage_for_versions([str(version["id"])])
        for run in runs:
            if run["id"] == version["indexing_run_id"] and run["status"] == "VERIFIED":
                return run
        raise ValueError("active document lacks a verified source indexing run")

    def _index_versions(
        self, versions, source_generation_id, target_generation_id
    ) -> list[dict]:
        source_generation_id = uuid.UUID(str(source_generation_id))
        results = []
        for version in versions:
            source_run = self._source_run(version)
            if source_run["generation_id"] != source_generation_id:
                raise ValueError(
                    "active document does not belong to the source generation"
                )
            _, text = self.artifacts.download_canonical(
                version["canonical_manifest_key"],
                self.work_root / "canonical" / uuid.uuid4().hex,
                expected_manifest_sha256=version["canonical_manifest_sha256"],
            )
            results.append(
                self.indexer.index(
                    TextDocument(str(version["id"]), text),
                    generation_id=target_generation_id,
                    canonical_sha256=version["canonical_sha256"],
                    encoder=self.encoder,
                    max_tokens=source_run["indexing_identity"]["chunking"][
                        "max_tokens"
                    ],
                    batch_size=source_run["indexing_identity"]["embedding"][
                        "batch_size"
                    ],
                )
            )
        return results

    def prepare(
        self, source_generation_id, name, configuration, *, document_ids=None
    ) -> dict:
        versions = self._active_versions(source_generation_id, document_ids)
        target = self.indexing.create_generation(name, configuration)
        self._index_versions(versions, source_generation_id, target["id"])
        return {
            "phase": "CANARY" if document_ids else "PREPARE",
            "generation_id": target["id"],
            "documents": len(versions),
            "publication_unchanged": True,
        }

    def expand(self, source_generation_id, target_generation_id) -> dict:
        versions = self._active_versions(source_generation_id)
        indexed = self._index_versions(
            versions, source_generation_id, target_generation_id
        )
        verified = sum(
            result["run"]["status"] == "VERIFIED"
            or result["status"] == "already_verified"
            for result in indexed
        )
        return {
            "phase": "EXPAND_REPLAY",
            "generation_id": target_generation_id,
            "documents": len(versions),
            "verified": verified,
            "publication_unchanged": True,
        }

    def _verified_target_runs(
        self, source_generation_id, target_generation_id, document_ids=None
    ):
        target_generation_id = uuid.UUID(str(target_generation_id))
        versions = self._active_versions(source_generation_id, document_ids)
        expected_ids = {str(version["id"]) for version in versions}
        runs = [
            run
            for run in self.indexing.artifact_references()
            if run["generation_id"] == target_generation_id
            and run["status"] == "VERIFIED"
            and run["document_version_id"] in expected_ids
        ]
        if len(runs) != len(expected_ids):
            raise ValueError("shadow generation coverage is incomplete")
        return versions, sorted(runs, key=lambda value: value["document_version_id"])

    def parity(
        self, source_generation_id, target_generation_id, *, document_ids=None
    ) -> dict:
        versions, runs = self._verified_target_runs(
            source_generation_id, target_generation_id, document_ids
        )
        matched = 0
        for version, run in zip(versions, runs, strict=True):
            if version["canonical_sha256"] != run["canonical_sha256"]:
                raise ValueError("shadow canonical hash differs from source")
            reference = ArtifactReference(
                prefix=run["artifact_manifest_key"].rsplit("/", 1)[0],
                manifest_key=run["artifact_manifest_key"],
                manifest_sha256=run["artifact_manifest_sha256"],
            )
            downloaded = self.indexer.store.download(
                reference, self.work_root / "parity" / uuid.uuid4().hex
            )
            rows, vectors, profile, _ = load_generation(downloaded["generation_dir"])
            backends = [
                self.qdrant_index.backend(
                    generation_id=generation_id,
                    encoder_profile_id=profile_id(profile),
                )
                for generation_id in (source_generation_id, target_generation_id)
            ]
            matches = [
                backend.search(
                    vectors[0],
                    document_version_ids=[str(version["id"])],
                    limit=len(rows),
                )
                for backend in backends
            ]
            expected = {row["chunk_id"] for row in rows}
            if any(
                {chunk_id for chunk_id, _ in result} != expected for result in matches
            ):
                raise ValueError("shadow retrieval differs from source retrieval")
            source_scores = dict(matches[0])
            target_scores = dict(matches[1])
            if any(
                abs(source_scores[key] - target_scores[key]) > 1e-5 for key in expected
            ):
                raise ValueError("shadow retrieval scores differ from source")
            matched += 1
        generation = self.indexing.get_generation(target_generation_id)
        return {
            "phase": "PARITY",
            "generation_id": target_generation_id,
            "matched_documents": matched,
            "parity": True,
            "semantic_quality": generation["configuration"].get(
                "semantic_quality", False
            ),
        }

    def switch(
        self, source_generation_id, target_generation_id, *, rollback=False
    ) -> dict:
        self.parity(source_generation_id, target_generation_id)
        _, runs = self._verified_target_runs(source_generation_id, target_generation_id)
        expected = [
            IndexingKey(
                run["document_version_id"],
                run["canonical_sha256"],
                run["indexing_identity"],
            )
            for run in runs
        ]
        activated = self.indexing.activate_generation(
            target_generation_id,
            expected,
            retire_generation_id=source_generation_id,
        )
        return {
            "phase": "SWITCH",
            "generation_id": activated["id"],
            "rollback": rollback,
            "status": activated["status"],
        }

    def contract(self, source_generation_id, target_generation_id) -> dict:
        active = self.indexing.active_generation()
        if active is None or active["id"] != uuid.UUID(str(target_generation_id)):
            raise ValueError("target generation is not active")
        source = self.indexing.get_generation(source_generation_id)
        if source is None or source["status"] != "RETIRED":
            raise ValueError("source generation is not retired")
        return {
            "phase": "CONTRACT",
            "generation_id": target_generation_id,
            "source_retained_for_rollback": True,
            "objects_deleted": False,
        }
