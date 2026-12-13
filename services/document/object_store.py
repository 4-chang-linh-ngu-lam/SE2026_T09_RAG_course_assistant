"""Raw and canonical artifact persistence with explicit completion manifests."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from services.rag.chunking.atomic_io import atomic_write_bytes
from services.rag.storage.s3 import S3Storage

CANONICAL_BUNDLE_VERSION = "lumi-canonical-bundle-1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _id(value: uuid.UUID | str, name: str) -> str:
    value = str(value)
    if not _ID.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identity(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


@dataclass(frozen=True)
class CanonicalUpload:
    manifest_key: str
    manifest_sha256: str
    canonical_sha256: str
    idp_run_id: str
    text: str
    bundle_bytes: int


class DocumentArtifactStore:
    def __init__(self, storage: S3Storage):
        self.storage = storage

    def upload_raw(
        self,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str,
        *,
        suffix: str,
        data: bytes,
        media_type: str,
    ) -> tuple[str, str]:
        if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
            raise ValueError("unsafe source suffix")
        if not data:
            raise ValueError("empty upload")
        key = f"documents/{_id(document_id, 'document_id')}/versions/{_id(version_id, 'version_id')}/raw/source{suffix}"
        stored = self.storage.put_bytes(key, data, content_type=media_type)
        return key, stored.sha256

    def upload_raw_stream(
        self,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str,
        *,
        suffix: str,
        stream,
        media_type: str,
        max_bytes: int,
    ) -> tuple[str, str]:
        if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
            raise ValueError("unsafe source suffix")
        key = f"documents/{_id(document_id, 'document_id')}/versions/{_id(version_id, 'version_id')}/raw/source{suffix}"
        stored = self.storage.put_stream(
            key,
            stream,
            content_type=media_type,
            max_bytes=max_bytes,
        )
        return key, stored.sha256

    def download_raw(
        self, key: str, expected_sha256: str, destination: str | Path
    ) -> Path:
        destination = Path(destination)
        atomic_write_bytes(
            destination, self.storage.read_bytes(key, expected_sha256=expected_sha256)
        )
        return destination

    def upload_canonical(
        self,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str,
        attempt_id: uuid.UUID | str,
        directory: str | Path,
        *,
        expected_source_sha256: str,
    ) -> CanonicalUpload:
        directory = Path(directory)
        canonical_path = directory / "canonical.json"
        manifest_path = directory / "manifest.json"
        canonical_bytes = canonical_path.read_bytes()
        canonical = json.loads(canonical_bytes)
        if canonical.get("source_sha256") != expected_source_sha256:
            raise ValueError("canonical source hash differs from uploaded raw file")
        page_files = sorted(
            path for path in (directory / "pages").glob("p*.md") if path.is_file()
        )
        required = [
            canonical_path,
            manifest_path,
            directory / "ingestion_report.json",
            *page_files,
        ]
        if any(not path.is_file() for path in required):
            raise ValueError("canonical bundle is incomplete")
        files = list(required)
        assets = directory / "assets"
        if assets.exists():
            files.extend(path for path in assets.rglob("*") if path.is_file())
        if any(path.is_symlink() for path in files):
            raise ValueError("canonical bundle cannot contain symlinks")
        payloads = {
            path.relative_to(directory).as_posix(): path.read_bytes() for path in files
        }
        manifest = json.loads(manifest_path.read_text("utf-8"))
        manifest.update(
            {
                "artifact_version": CANONICAL_BUNDLE_VERSION,
                "document_id": _id(document_id, "document_id"),
                "document_version_id": _id(version_id, "version_id"),
                "attempt_id": _id(attempt_id, "attempt_id"),
                "canonical_sha256": _sha(canonical_bytes),
                "artifacts": {
                    name: _sha(payload)
                    for name, payload in payloads.items()
                    if name != "manifest.json"
                },
            }
        )
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, allow_nan=False
        ).encode()
        atomic_write_bytes(manifest_path, manifest_bytes)
        payloads["manifest.json"] = manifest_bytes
        text = "\n\n".join(
            payloads[path.relative_to(directory).as_posix()].decode("utf-8").strip()
            for path in page_files
        ).strip()
        if not text:
            raise ValueError("canonical bundle has no indexable text")
        prefix = (
            f"documents/{_id(document_id, 'document_id')}/versions/"
            f"{_id(version_id, 'version_id')}/canonical/{_id(attempt_id, 'attempt_id')}"
        )
        for name, payload in payloads.items():
            if name == "manifest.json":
                continue
            if name.endswith((".json", ".jsonl")):
                content_type = "application/json"
            elif name.endswith(".md"):
                content_type = "text/markdown"
            else:
                content_type = "application/octet-stream"
            self.storage.put_bytes(
                f"{prefix}/{name}", payload, content_type=content_type
            )
        manifest_key = f"{prefix}/manifest.json"
        self.storage.put_bytes(
            manifest_key, manifest_bytes, content_type="application/json"
        )
        return CanonicalUpload(
            manifest_key=manifest_key,
            manifest_sha256=_sha(manifest_bytes),
            canonical_sha256=_sha(canonical_bytes),
            idp_run_id=str(manifest.get("run_id") or _identity(attempt_id)),
            text=text,
            bundle_bytes=sum(len(payload) for payload in payloads.values()),
        )

    def download_canonical(
        self,
        manifest_key: str,
        destination: str | Path,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> tuple[dict, str]:
        destination = Path(destination)
        if destination.exists() and (
            not destination.is_dir() or any(destination.iterdir())
        ):
            raise ValueError("canonical destination must be new or empty")
        destination.mkdir(parents=True, exist_ok=True)
        manifest_bytes = self.storage.read_bytes(
            manifest_key, expected_sha256=expected_manifest_sha256
        )
        manifest = json.loads(manifest_bytes)
        if manifest.get("artifact_version") != CANONICAL_BUNDLE_VERSION:
            raise ValueError("unsupported canonical bundle")
        prefix = manifest_key.rsplit("/", 1)[0]
        payloads = {}
        for name, expected in manifest["artifacts"].items():
            payload = self.storage.read_bytes(
                f"{prefix}/{name}", expected_sha256=expected
            )
            payloads[name] = payload
            atomic_write_bytes(destination / name, payload)
        atomic_write_bytes(destination / "manifest.json", manifest_bytes)
        text = "\n\n".join(
            payload.decode("utf-8").strip()
            for name, payload in sorted(payloads.items())
            if name.startswith("pages/") and name.endswith(".md")
        ).strip()
        if not text:
            raise ValueError("canonical bundle has no indexable text")
        return manifest, text
