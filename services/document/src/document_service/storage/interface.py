from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PureWindowsPath
from typing import BinaryIO, Protocol


class StorageError(Exception):
    """Base class for storage failures safe to map to service-level errors."""


class InvalidStorageKey(StorageError):
    pass


class ObjectNotFound(StorageError):
    pass


class ObjectAlreadyExists(StorageError):
    pass


class StorageSecurityError(StorageError):
    pass


class StorageUnavailable(StorageError):
    pass


_KEY_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def validate_storage_key(key: str) -> tuple[str, ...]:
    if not isinstance(key, str) or not key or len(key) > 1024 or "\x00" in key:
        raise InvalidStorageKey("Storage key is invalid")
    windows_path = PureWindowsPath(key)
    if key.startswith(("/", "\\")) or "\\" in key or windows_path.drive or windows_path.root:
        raise InvalidStorageKey("Storage key must be a relative POSIX key")
    parts = tuple(key.split("/"))
    if any(
        not part or part in {".", ".."} or part.endswith(".") or not _KEY_PART.fullmatch(part)
        for part in parts
    ):
        raise InvalidStorageKey("Storage key contains an invalid path component")
    if any(part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES for part in parts):
        raise InvalidStorageKey("Storage key contains a reserved path component")
    return parts


@dataclass(frozen=True)
class StorageMetadata:
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class StaleTemporaryObject:
    temporary_key: str
    modified_at: datetime


class StorageBackend(Protocol):
    """Storage contract; callers own streams returned by `open_read`."""

    def write(self, key: str, source: BinaryIO, *, chunk_size: int = 64 * 1024) -> StorageMetadata:
        """Publish immutable object; return metadata once the final key is atomically visible.

        The input stream remains caller-owned. Temporary-file cleanup after publication is
        best-effort and must not change the successful commit result.
        """
        ...

    def open_read(self, key: str) -> BinaryIO: ...

    def metadata(self, key: str) -> StorageMetadata: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> bool: ...

    def list_stale_temporary_objects(self, older_than: datetime) -> list[StaleTemporaryObject]: ...
