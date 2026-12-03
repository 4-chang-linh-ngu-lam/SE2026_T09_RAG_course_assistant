from __future__ import annotations

import hashlib
import tempfile
from datetime import UTC, datetime
from typing import BinaryIO

try:
    from google.api_core.exceptions import GoogleAPICallError
    from google.auth.exceptions import GoogleAuthError
except ImportError:  # Local tests inject a fake client without the cloud extra.
    class GoogleAPICallError(Exception):
        pass

    class GoogleAuthError(Exception):
        pass

from document_service.storage.interface import (
    InvalidStorageKey,
    ObjectAlreadyExists,
    ObjectNotFound,
    StaleTemporaryObject,
    StorageMetadata,
    StorageSecurityError,
    StorageUnavailable,
    validate_storage_key,
)

_SHA256_METADATA_KEY = "lumi-sha256"
_TEMP_PREFIX = ".lumi-write-"
_TEMP_SUFFIX = ".tmp"


def _status_code(error: Exception) -> int | None:
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return code
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


class GoogleCloudStorage:
    """ADC-backed immutable object storage with generation preconditions."""

    def __init__(
        self, bucket_name: str, *, prefix: str = "", max_object_bytes: int | None = None,
        client=None,
    ) -> None:
        if not isinstance(bucket_name, str) or not bucket_name.strip():
            raise StorageUnavailable("GCS bucket is not configured")
        if prefix:
            validate_storage_key(prefix.rstrip("/"))
        if client is None:
            try:
                from google.cloud import storage

                client = storage.Client()
            except (ImportError, GoogleAPICallError, GoogleAuthError, OSError, ValueError):
                raise StorageUnavailable("GCS client credentials are unavailable") from None
        try:
            self._bucket = client.bucket(bucket_name.strip())
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError):
            raise StorageUnavailable("GCS bucket client could not be initialized") from None
        self._prefix = prefix.strip("/")
        if max_object_bytes is not None and (type(max_object_bytes) is not int or max_object_bytes < 1):
            raise ValueError("max_object_bytes must be a positive integer")
        self._max_object_bytes = max_object_bytes

    def _blob(self, key: str):
        parts = validate_storage_key(key)
        name = "/".join((*((self._prefix,) if self._prefix else ()), *parts))
        try:
            return self._bucket.blob(name)
        except (GoogleAPICallError, OSError, TypeError, ValueError):
            raise StorageUnavailable("GCS object could not be addressed") from None

    @staticmethod
    def _metadata(blob) -> StorageMetadata:
        metadata = blob.metadata or {}
        sha256 = metadata.get(_SHA256_METADATA_KEY)
        size = blob.size
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or any(character not in "0123456789abcdef" for character in sha256)
            or type(size) is not int
            or size < 0
        ):
            raise StorageSecurityError("GCS object integrity metadata is invalid")
        return StorageMetadata(size_bytes=size, sha256=sha256)

    def write(self, key: str, source: BinaryIO, *, chunk_size: int = 64 * 1024) -> StorageMetadata:
        if type(chunk_size) is not int or chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        blob = self._blob(key)
        digest = hashlib.sha256()
        size_bytes = 0
        try:
            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as staged:
                while True:
                    chunk = source.read(chunk_size)
                    if chunk == b"":
                        break
                    if not isinstance(chunk, bytes):
                        raise TypeError("source stream must return bytes")
                    staged.write(chunk)
                    digest.update(chunk)
                    size_bytes += len(chunk)
                    if self._max_object_bytes is not None and size_bytes > self._max_object_bytes:
                        raise StorageSecurityError("GCS object exceeds the configured size limit")
                sha256 = digest.hexdigest()
                blob.metadata = {_SHA256_METADATA_KEY: sha256}
                staged.seek(0)
                blob.upload_from_file(
                    staged,
                    rewind=True,
                    size=size_bytes,
                    if_generation_match=0,
                )
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            if _status_code(exc) == 412:
                raise ObjectAlreadyExists("A stored object already uses this key") from None
            if isinstance(exc, (InvalidStorageKey, ObjectAlreadyExists, StorageSecurityError)):
                raise
            raise StorageUnavailable("Unable to publish the GCS object") from None
        return StorageMetadata(size_bytes=size_bytes, sha256=sha256)

    def open_read(self, key: str) -> BinaryIO:
        blob = self._blob(key)
        staged = None
        try:
            blob.reload()
            expected = self._metadata(blob)
            if self._max_object_bytes is not None and expected.size_bytes > self._max_object_bytes:
                raise StorageSecurityError("GCS object exceeds the configured size limit")
            if blob.generation is None:
                raise StorageSecurityError("GCS object generation is unavailable")
            pinned = self._bucket.blob(blob.name, generation=blob.generation)
            staged = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")  # noqa: SIM115 - ownership is transferred to the caller on success
            digest = hashlib.sha256()
            size = 0
            with pinned.open("rb") as source:
                while chunk := source.read(64 * 1024):
                    size += len(chunk)
                    if size > expected.size_bytes:
                        raise StorageSecurityError("GCS object size does not match metadata")
                    digest.update(chunk)
                    staged.write(chunk)
            if size != expected.size_bytes or digest.hexdigest() != expected.sha256:
                raise StorageSecurityError("GCS object checksum does not match metadata")
            staged.seek(0)
            return staged
        except StorageSecurityError:
            if staged is not None:
                staged.close()
            raise
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            if staged is not None:
                staged.close()
            if _status_code(exc) == 404:
                raise ObjectNotFound("Stored object was not found") from None
            if isinstance(exc, (InvalidStorageKey, ObjectNotFound, StorageSecurityError)):
                raise
            raise StorageUnavailable("Unable to open the GCS object") from None

    def metadata(self, key: str) -> StorageMetadata:
        digest = hashlib.sha256()
        size = 0
        with self.open_read(key) as source:
            while chunk := source.read(64 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return StorageMetadata(size_bytes=size, sha256=digest.hexdigest())

    def exists(self, key: str) -> bool:
        blob = self._blob(key)
        try:
            blob.reload()
            self._metadata(blob)
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError) as exc:
            if _status_code(exc) == 404:
                return False
            if isinstance(exc, (InvalidStorageKey, StorageSecurityError)):
                raise
            raise StorageUnavailable("Unable to inspect GCS object existence") from None
        return True

    def delete(self, key: str) -> bool:
        blob = self._blob(key)
        try:
            blob.reload()
            generation = blob.generation
            if generation is None:
                raise StorageSecurityError("GCS object generation is unavailable")
            blob.delete(if_generation_match=generation)
        except (
            GoogleAPICallError,
            GoogleAuthError,
            OSError,
            StorageSecurityError,
            TypeError,
            ValueError,
        ) as exc:
            if _status_code(exc) == 404:
                return False
            if _status_code(exc) == 412:
                raise StorageUnavailable("GCS object changed before deletion") from None
            if isinstance(exc, (InvalidStorageKey, StorageSecurityError)):
                raise
            raise StorageUnavailable("Unable to delete the GCS object") from None
        return True

    def list_stale_temporary_objects(self, older_than: datetime) -> list[StaleTemporaryObject]:
        if older_than.tzinfo is None or older_than.utcoffset() is None:
            raise ValueError("older_than must be timezone-aware")
        prefix = f"{self._prefix}/" if self._prefix else ""
        stale = []
        try:
            blobs = self._bucket.list_blobs(prefix=prefix)
            for blob in blobs:
                name = blob.name[len(prefix):] if prefix and blob.name.startswith(prefix) else blob.name
                modified = blob.updated
                if (
                    isinstance(name, str)
                    and name.rsplit("/", 1)[-1].startswith(_TEMP_PREFIX)
                    and name.rsplit("/", 1)[-1].endswith(_TEMP_SUFFIX)
                    and isinstance(modified, datetime)
                ):
                    modified = modified.replace(tzinfo=modified.tzinfo or UTC)
                    if modified <= older_than:
                        stale.append(StaleTemporaryObject(temporary_key=name, modified_at=modified))
        except (GoogleAPICallError, GoogleAuthError, OSError, TypeError, ValueError):
            raise StorageUnavailable("Unable to list stale GCS temporary objects") from None
        return sorted(stale, key=lambda item: item.temporary_key)
