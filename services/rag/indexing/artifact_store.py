"""S3 persistence for complete immutable indexing bundles."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes
from ..storage.s3 import S3Storage
from .rag_corpus import load_index_bundle

CORPUS_FILES = (
    "sources.json",
    "bundles.json",
    "embeddings/vectors.npy",
    "embeddings/rows.jsonl",
    "embeddings/profile.json",
    "embeddings/manifest.json",
    "manifest.json",
)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _identity(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ArtifactReference:
    prefix: str
    manifest_key: str
    manifest_sha256: str


class S3CorpusStore:
    def __init__(self, storage: S3Storage, *, root_prefix: str = "ai/corpora"):
        self.storage = storage
        self.root_prefix = root_prefix.strip("/")

    def reference(
        self, generation_id: str, document_version_id: str, attempt_id: str
    ) -> ArtifactReference:
        generation_id = _identity(generation_id, "generation_id")
        document_version_id = _identity(document_version_id, "document_version_id")
        attempt_id = _identity(attempt_id, "attempt_id")
        prefix = (
            f"{self.root_prefix}/{generation_id}/{document_version_id}/{attempt_id}"
        )
        key = f"{prefix}/manifest.json"
        head = self.storage.head(key)
        return ArtifactReference(prefix, key, head.sha256 if head else "")

    def upload(
        self,
        directory: str | Path,
        *,
        generation_id: str,
        document_version_id: str,
        attempt_id: str,
    ) -> ArtifactReference:
        directory = Path(directory)
        load_index_bundle(directory)
        actual = {
            str(path.relative_to(directory).as_posix())
            for path in directory.rglob("*")
            if path.is_file()
        }
        if actual != set(CORPUS_FILES):
            raise ValueError(
                "corpus directory does not match the supported bundle contract"
            )
        reference = self.reference(generation_id, document_version_id, attempt_id)
        payloads = {name: (directory / name).read_bytes() for name in CORPUS_FILES}
        for name in CORPUS_FILES:
            if name == "manifest.json":
                continue
            content_type = (
                "application/json"
                if name.endswith((".json", ".jsonl"))
                else "application/octet-stream"
            )
            self.storage.put_bytes(
                f"{reference.prefix}/{name}", payloads[name], content_type=content_type
            )
        manifest = payloads["manifest.json"]
        self.storage.put_bytes(
            reference.manifest_key, manifest, content_type="application/json"
        )
        return ArtifactReference(
            reference.prefix, reference.manifest_key, _sha(manifest)
        )

    def download(self, reference: ArtifactReference, destination: str | Path) -> dict:
        destination = Path(destination)
        if destination.exists() and (
            not destination.is_dir() or any(destination.iterdir())
        ):
            raise ValueError("corpus download destination must be new or empty")
        destination.mkdir(parents=True, exist_ok=True)
        manifest = self.storage.read_bytes(
            reference.manifest_key, expected_sha256=reference.manifest_sha256
        )
        json.loads(manifest)
        for name in CORPUS_FILES:
            if name == "manifest.json":
                continue
            payload = self.storage.read_bytes(f"{reference.prefix}/{name}")
            atomic_write_bytes(destination / name, payload)
        atomic_write_bytes(destination / "manifest.json", manifest)
        return load_index_bundle(destination)
