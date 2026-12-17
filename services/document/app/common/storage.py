import os
import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from typing import Annotated, BinaryIO, Protocol
from uuid import uuid4

from fastapi import Depends
from sqlalchemy.exc import DBAPIError

from app.common.config import get_settings
from app.common.errors import AppError

CHUNK_SIZE = 1024 * 1024
KEY_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
WINDOWS_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)


class StorageBackend(Protocol):
    def save_bytes(self, key: str, data: bytes, *, expected_sha256: str | None = None) -> str: ...

    def save_file(
        self, key: str, source: BinaryIO, *, expected_sha256: str | None = None
    ) -> str: ...

    def open_stream(self, key: str) -> BinaryIO: ...

    def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def check_ready(self) -> bool: ...


class StorageIntegrityError(OSError):
    pass


class LocalVolumeStorage:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        parts = key.split("/")
        if any(
            not KEY_PART.fullmatch(part)
            or part.endswith(".")
            or WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0])
            for part in parts
        ):
            raise ValueError("Invalid storage key")
        path = self.root
        for part in parts:
            path /= part
            if path.is_symlink() or path.is_junction():
                raise ValueError("Invalid storage key")
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("Invalid storage key")
        return path

    def save_bytes(self, key: str, data: bytes, *, expected_sha256: str | None = None) -> str:
        return self.save_file(key, BytesIO(data), expected_sha256=expected_sha256)

    def save_file(self, key: str, source: BinaryIO, *, expected_sha256: str | None = None) -> str:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        digest = sha256()
        try:
            with NamedTemporaryFile(dir=target.parent, mode="w+b", delete=False) as temp:
                temp_path = Path(temp.name)
                while chunk := source.read(CHUNK_SIZE):
                    temp.write(chunk)
                    digest.update(chunk)
                checksum = digest.hexdigest()
                temp.flush()
                os.fsync(temp.fileno())
                temp.seek(0)
                if file_digest(temp, "sha256").hexdigest() != checksum or (
                    expected_sha256 is not None and expected_sha256 != checksum
                ):
                    raise StorageIntegrityError("Blob checksum mismatch")
            os.replace(temp_path, target)
            return checksum
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def open_stream(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes:
        with self.open_stream(key) as stream:
            data = stream.read()
        if expected_sha256 is not None and sha256(data).hexdigest() != expected_sha256:
            raise StorageIntegrityError("Blob checksum mismatch")
        return data

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def check_ready(self) -> bool:
        key = f"health/{uuid4()}"
        try:
            checksum = self.save_bytes(key, b"ready")
            try:
                return self.read_bytes(key, expected_sha256=checksum) == b"ready"
            finally:
                self.delete(key)
        except (OSError, ValueError):
            return False


class GcsStorageBackend:
    def __init__(self, bucket, *, prefix: str = "documents"):
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        if self.prefix:
            _validate_object_key(self.prefix)

    def _blob(self, key: str):
        object_key = _validate_object_key(key)
        if self.prefix:
            object_key = f"{self.prefix}/{object_key}"
        return self.bucket.blob(object_key)

    def save_bytes(self, key: str, data: bytes, *, expected_sha256: str | None = None) -> str:
        return self.save_file(key, BytesIO(data), expected_sha256=expected_sha256)

    def save_file(self, key: str, source: BinaryIO, *, expected_sha256: str | None = None) -> str:
        blob = self._blob(key)
        digest = sha256()
        size = 0
        try:
            with SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as staged:
                while chunk := source.read(CHUNK_SIZE):
                    if not isinstance(chunk, bytes):
                        raise StorageIntegrityError("Storage input must return bytes")
                    staged.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                checksum = digest.hexdigest()
                if expected_sha256 is not None and checksum != expected_sha256:
                    raise StorageIntegrityError("Blob checksum mismatch")
                staged.seek(0)
                blob.metadata = {"sha256": checksum}
                blob.upload_from_file(staged, rewind=False, size=size, checksum="auto")
            return checksum
        except (OSError, StorageIntegrityError):
            raise
        except Exception as exc:
            raise OSError("Unable to store object in GCS") from exc

    def open_stream(self, key: str) -> BinaryIO:
        try:
            return self._blob(key).open("rb")
        except Exception as exc:
            if getattr(exc, "code", None) == 404:
                raise FileNotFoundError(key) from None
            raise OSError("Unable to read object from GCS") from exc

    def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes:
        with self.open_stream(key) as stream:
            data = stream.read()
        if expected_sha256 is not None and sha256(data).hexdigest() != expected_sha256:
            raise StorageIntegrityError("Blob checksum mismatch")
        return data

    def exists(self, key: str) -> bool:
        try:
            return bool(self._blob(key).exists())
        except Exception as exc:
            raise OSError("Unable to check GCS object") from exc

    def delete(self, key: str) -> None:
        try:
            self._blob(key).delete()
        except Exception as exc:
            if getattr(exc, "code", None) != 404:
                raise OSError("Unable to delete GCS object") from exc

    def check_ready(self) -> bool:
        key = f"health/{uuid4()}"
        try:
            checksum = self.save_bytes(key, b"ready")
            try:
                return self.read_bytes(key, expected_sha256=checksum) == b"ready"
            finally:
                self.delete(key)
        except (OSError, ValueError):
            return False


def _validate_object_key(key: str) -> str:
    parts = key.split("/")
    if not parts or any(
        not KEY_PART.fullmatch(part)
        or part.endswith(".")
        or WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0])
        for part in parts
    ):
        raise ValueError("Invalid storage key")
    return "/".join(parts)


def get_storage() -> StorageBackend:
    settings = get_settings()
    if settings.document_storage_mode == "s3":
        from app.common.s3_storage import S3VolumeStorage

        return S3VolumeStorage(
            settings.document_s3_bucket or "",
            endpoint_url=settings.document_s3_endpoint_url,
            access_key_id=(
                settings.document_s3_access_key.get_secret_value()
                if settings.document_s3_access_key is not None
                else None
            ),
            secret_access_key=(
                settings.document_s3_secret_key.get_secret_value()
                if settings.document_s3_secret_key is not None
                else None
            ),
            region_name=settings.document_s3_region,
            server_side_encryption=settings.document_s3_sse,
            sse_kms_key_id=settings.document_s3_sse_kms_key_id,
        )
    if settings.document_storage_backend == "gcs":
        if not settings.document_gcs_bucket_name:
            raise RuntimeError("DOCUMENT_GCS_BUCKET_NAME is required for GCS storage")
        from google.cloud import storage

        return GcsStorageBackend(
            storage.Client().bucket(settings.document_gcs_bucket_name),
            prefix=settings.document_gcs_prefix,
        )
    return LocalVolumeStorage(settings.document_storage_path)


Storage = Annotated[StorageBackend, Depends(get_storage)]


@contextmanager
def staged_upload(
    storage: StorageBackend, key: str, source: BinaryIO, *, expected_sha256: str
) -> Iterator[str]:
    try:
        checksum = storage.save_file(key, source, expected_sha256=expected_sha256)
    except OSError as exc:
        raise AppError(503) from exc
    try:
        yield checksum
    except Exception as exc:
        # A lost connection during commit can leave the outcome unknown. Keep the blob
        # in that case so a committed version still has an original file.
        if not isinstance(exc, DBAPIError) or not exc.connection_invalidated:
            with suppress(OSError):
                storage.delete(key)
        raise
