from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

try:
    from google.api_core.exceptions import GoogleAPICallError
    from google.auth.exceptions import GoogleAuthError
except ImportError:  # Local tests can inject a fake GCS client without the Cloud Run extra.
    class GoogleAPICallError(Exception):
        pass

    class GoogleAuthError(Exception):
        pass


class IndexStorageError(RuntimeError):
    """A versioned AI index object could not be persisted or verified."""


class AIIndexStorage:
    """Keep the local profile and add immutable GCS generations for Cloud Run."""

    def __init__(self, root: Path, *, backend: str = "local", bucket_name: str | None = None,
                 prefix: str = "rag/indexes", client=None):
        self.root = Path(root).expanduser()
        self.backend = backend
        self._prefix = prefix.strip("/")
        self._cache: dict[UUID, Path] = {}
        self._lock = threading.RLock()
        if not self.root.is_absolute():
            raise IndexStorageError("AI index cache root must be absolute")
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise IndexStorageError("AI index cache root is unavailable") from None
        if backend not in {"local", "gcs"}:
            raise IndexStorageError("AI index storage backend is unsupported")
        self._bucket = None
        if backend == "gcs":
            if not bucket_name:
                raise IndexStorageError("AI index GCS bucket is not configured")
            if client is None:
                try:
                    from google.cloud import storage

                    client = storage.Client()
                except (ImportError, GoogleAPICallError, GoogleAuthError, OSError, ValueError):
                    raise IndexStorageError("AI index GCS client is unavailable") from None
            try:
                self._bucket = client.bucket(bucket_name)
            except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError):
                raise IndexStorageError("AI index GCS bucket could not be initialized") from None

    def _base(self, generation_id: UUID) -> str:
        suffix = f"generations/{generation_id}"
        return f"{self._prefix}/{suffix}" if self._prefix else suffix

    def _uri(self, generation_id: UUID) -> str:
        return f"gs://{self._bucket.name}/{self._base(generation_id)}"

    def publish_generation(self, generation_id: UUID, local_path: Path) -> str:
        if self.backend == "local":
            return str(Path(local_path).resolve(strict=True))
        try:
            root = self.root.resolve(strict=True)
            source = Path(local_path).resolve(strict=True)
            if source.parent != root or not source.is_dir() or source.is_symlink():
                raise IndexStorageError("AI index generation directory is invalid")
            base = self._base(generation_id)
            entries = []
            for path in sorted(source.rglob("*")):
                if path.is_symlink():
                    raise IndexStorageError("AI index generations cannot contain symlinks")
                if not path.is_file():
                    continue
                relative = path.relative_to(source).as_posix()
                _validate_relative_path(relative)
                digest, size = _sha256(path)
                blob = self._bucket.blob(f"{base}/{relative}")
                blob.metadata = {"lumi-sha256": digest}
                try:
                    blob.upload_from_filename(path, if_generation_match=0)
                except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
                    if _status_code(exc) != 412:
                        raise
                    blob.reload()
                    if blob.size != size or (blob.metadata or {}).get("lumi-sha256") != digest:
                        raise IndexStorageError("AI index immutable object conflicts with existing data") from None
                entries.append({"path": relative, "sha256": digest, "size_bytes": size})
            if not entries:
                raise IndexStorageError("AI index generation is empty")
            manifest = json.dumps(
                {
                    "format": "lumi-ai-index-generation-v1",
                    "generation_id": str(generation_id),
                    "files": entries,
                },
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            manifest_blob = self._bucket.blob(f"{base}/generation.manifest.json")
            manifest_blob.metadata = {"lumi-sha256": hashlib.sha256(manifest).hexdigest()}
            try:
                manifest_blob.upload_from_string(
                    manifest,
                    content_type="application/json",
                    if_generation_match=0,
                )
            except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
                if _status_code(exc) != 412:
                    raise
                if manifest_blob.download_as_bytes() != manifest:
                    raise IndexStorageError("AI index manifest conflicts with existing data") from None
        except IndexStorageError:
            raise
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            raise IndexStorageError("AI index generation upload failed") from exc
        return self._uri(generation_id)

    def resolve_generation(self, generation_id: UUID, artifact_path: str | None) -> Path | None:
        if self.backend == "local":
            try:
                root = self.root.resolve(strict=True)
                path = root / str(generation_id)
                if artifact_path == str(path) and path.resolve(strict=True) == path and path.is_dir():
                    return path
            except (OSError, ValueError):
                pass
            return None
        if artifact_path != self._uri(generation_id):
            return None
        with self._lock:
            cached = self._cache.get(generation_id)
            if cached is not None and cached.is_dir():
                return cached
            local = self._materialize(generation_id)
            self._cache[generation_id] = local
            return local

    def evict(self, generation_id: UUID) -> None:
        """Remove only disposable local cache; immutable GCS objects are never deleted here."""
        with self._lock:
            local = self._cache.pop(generation_id, None)
        if local is not None:
            _remove_tree(local)

    def clear_cache(self) -> None:
        with self._lock:
            cached = tuple(self._cache.values())
            self._cache.clear()
        for path in cached:
            _remove_tree(path)

    def _materialize(self, generation_id: UUID) -> Path:
        base = self._base(generation_id)
        manifest_blob = self._bucket.blob(f"{base}/generation.manifest.json")
        try:
            manifest_blob.reload()
            manifest_hash = (manifest_blob.metadata or {}).get("lumi-sha256")
            manifest_bytes = manifest_blob.download_as_bytes(
                if_generation_match=manifest_blob.generation
            )
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            raise IndexStorageError("AI index generation manifest is unavailable") from exc
        if (
            not isinstance(manifest_hash, str)
            or hashlib.sha256(manifest_bytes).hexdigest() != manifest_hash
        ):
            raise IndexStorageError("AI index generation manifest checksum is invalid")
        try:
            manifest = json.loads(manifest_bytes)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise IndexStorageError("AI index generation manifest is invalid") from None
        if not isinstance(manifest, dict) or manifest.get("generation_id") != str(generation_id):
            raise IndexStorageError("AI index generation manifest does not match its database pointer")
        entries = manifest.get("files")
        if (
            manifest.get("format") != "lumi-ai-index-generation-v1"
            or not isinstance(entries, list)
            or not entries
            or len(entries) > 100_000
        ):
            raise IndexStorageError("AI index generation manifest is invalid")
        relative_names = []
        for item in entries:
            relative = item.get("path") if isinstance(item, dict) else None
            _validate_relative_path(relative)
            relative_names.append(relative)
        if len(set(relative_names)) != len(relative_names):
            raise IndexStorageError("AI index generation manifest contains duplicate paths")

        temporary = Path(tempfile.mkdtemp(prefix=f".gcs-{generation_id}-", dir=self.root))
        cache_path = self.root / f".cache-{generation_id}-{uuid4().hex}"
        try:
            for item in entries:
                relative = item.get("path") if isinstance(item, dict) else None
                expected_sha = item.get("sha256") if isinstance(item, dict) else None
                expected_size = item.get("size_bytes") if isinstance(item, dict) else None
                _validate_relative_path(relative)
                if (
                    not isinstance(expected_sha, str)
                    or len(expected_sha) != 64
                    or any(char not in "0123456789abcdef" for char in expected_sha)
                    or type(expected_size) is not int
                    or expected_size < 0
                ):
                    raise IndexStorageError("AI index object metadata is invalid")
                blob = self._bucket.blob(f"{base}/{relative}")
                blob.reload()
                if blob.size != expected_size or (blob.metadata or {}).get("lumi-sha256") != expected_sha:
                    raise IndexStorageError("AI index object metadata differs from the manifest")
                destination = temporary.joinpath(*PurePosixPath(relative).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("wb") as output:
                    blob.download_to_file(output, if_generation_match=blob.generation)
                actual_sha, actual_size = _sha256(destination)
                if actual_sha != expected_sha or actual_size != expected_size:
                    raise IndexStorageError("AI index object checksum is invalid")
            os.replace(temporary, cache_path)
        except IndexStorageError:
            _remove_tree(temporary)
            raise
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            _remove_tree(temporary)
            raise IndexStorageError("AI index generation download failed") from exc
        return cache_path


def _validate_relative_path(value: object) -> None:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise IndexStorageError("AI index object path is invalid")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts) or PurePosixPath(value).is_absolute():
        raise IndexStorageError("AI index object path is invalid")


def _sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(64 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _status_code(error: Exception) -> int | None:
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return code
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _remove_tree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
