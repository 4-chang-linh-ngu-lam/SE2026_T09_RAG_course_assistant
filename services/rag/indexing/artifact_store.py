"""S3 persistence and content-addressed local hydration for immutable RAG corpus bundles."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes
from ..storage.s3 import S3Storage
from .rag_corpus import load_index_bundle

_EMBEDDING_REQUIRED_FILES = frozenset(
    {
        "embeddings/vectors.npy",
        "embeddings/rows.jsonl",
        "embeddings/profile.json",
        "embeddings/manifest.json",
    }
)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _identity(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _content_type(name: str) -> str:
    return "application/json" if name.endswith((".json", ".jsonl")) else "application/octet-stream"


def _manifest_bundle_files(manifest: dict) -> list[str]:
    """Derive exact non-manifest bundle file paths from ``manifest.json``."""
    payload_hashes = manifest.get("payload_sha256")
    if not isinstance(payload_hashes, dict) or not payload_hashes:
        raise ValueError("corpus manifest lacks payload_sha256")
    files = set(payload_hashes.keys()) | set(_EMBEDDING_REQUIRED_FILES)
    files.discard("manifest.json")
    for rel in files:
        if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in rel.split("/"):
            raise ValueError(f"unsafe bundle file path in manifest: {rel!r}")
    return sorted(files)


def _stream_to_file(body, target: Path, *, expected_sha256: str | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp_path.open("wb") as out:
            while True:
                chunk = body.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if expected_sha256 is not None and digest.hexdigest() != expected_sha256:
            raise ValueError(f"downloaded bundle file checksum mismatch: {target.name}")
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        close = getattr(body, "close", None)
        if callable(close):
            close()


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
        prefix = f"{self.root_prefix}/{generation_id}/{document_version_id}/{attempt_id}"
        key = f"{prefix}/manifest.json"
        head = self.storage.head(key)
        return ArtifactReference(prefix, key, head.sha256 if head else "")

    def reference_from_manifest(
        self, manifest_key: str, manifest_sha256: str
    ) -> ArtifactReference:
        key = manifest_key.strip("/")
        if not key.endswith("/manifest.json"):
            raise ValueError("manifest_key must end with /manifest.json")
        if not isinstance(manifest_sha256, str) or not _SHA256_RE.fullmatch(manifest_sha256):
            raise ValueError("valid 64-char hex manifest_sha256 required")
        prefix = key[: -len("/manifest.json")]
        return ArtifactReference(prefix=prefix, manifest_key=key, manifest_sha256=manifest_sha256)

    def upload(
        self,
        directory: str | Path,
        *,
        generation_id: str,
        document_version_id: str,
        attempt_id: str,
    ) -> ArtifactReference:
        directory = Path(directory)
        loaded = load_index_bundle(directory)
        manifest_files = _manifest_bundle_files(loaded["manifest"])
        expected_all = set(manifest_files) | {"manifest.json"}
        actual = {
            str(path.relative_to(directory).as_posix())
            for path in directory.rglob("*")
            if path.is_file()
        }
        if actual != expected_all:
            raise ValueError(
                "corpus directory does not match the manifest-declared bundle contract"
            )
        reference = self.reference(generation_id, document_version_id, attempt_id)
        for name in manifest_files:
            with (directory / name).open("rb") as stream:
                self.storage.put_stream(
                    f"{reference.prefix}/{name}",
                    stream,
                    content_type=_content_type(name),
                )
        manifest_bytes = (directory / "manifest.json").read_bytes()
        self.storage.put_bytes(
            reference.manifest_key,
            manifest_bytes,
            content_type="application/json",
        )
        return ArtifactReference(
            reference.prefix, reference.manifest_key, _sha(manifest_bytes)
        )

    def download(self, reference: ArtifactReference, destination: str | Path) -> dict:
        destination = Path(destination)
        if destination.exists() and (
            not destination.is_dir() or any(destination.iterdir())
        ):
            raise ValueError("corpus download destination must be new or empty")
        destination.mkdir(parents=True, exist_ok=True)
        manifest_bytes = self.storage.read_bytes(
            reference.manifest_key, expected_sha256=reference.manifest_sha256
        )
        manifest = json.loads(manifest_bytes)
        manifest_files = _manifest_bundle_files(manifest)
        payload_hashes = manifest.get("payload_sha256", {})
        for name in manifest_files:
            body = self.storage.open(f"{reference.prefix}/{name}")
            _stream_to_file(
                body,
                destination / name,
                expected_sha256=payload_hashes.get(name),
            )
        atomic_write_bytes(destination / "manifest.json", manifest_bytes)
        return load_index_bundle(destination)

    def hydrate_to_cache(
        self, reference: ArtifactReference, cache_root: str | Path
    ) -> Path:
        """Ensure content-addressed ``cache_root/bundles/<manifest_sha256>`` is present."""
        if not _SHA256_RE.fullmatch(reference.manifest_sha256):
            raise ValueError("valid manifest_sha256 required for cache hydration")
        bundles_dir = Path(cache_root).resolve() / "bundles"
        bundles_dir.mkdir(parents=True, exist_ok=True)
        target = bundles_dir / reference.manifest_sha256
        manifest_file = target / "manifest.json"
        if manifest_file.is_file() and _sha(manifest_file.read_bytes()) == reference.manifest_sha256:
            return target

        staging = bundles_dir / f".staging-{reference.manifest_sha256[:12]}-{uuid.uuid4().hex}"
        try:
            self.download(reference, staging)
            if target.exists():
                if (
                    manifest_file.is_file()
                    and _sha(manifest_file.read_bytes()) == reference.manifest_sha256
                ):
                    return target
                shutil.rmtree(target, ignore_errors=True)
            os.replace(staging, target)
            return target
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
