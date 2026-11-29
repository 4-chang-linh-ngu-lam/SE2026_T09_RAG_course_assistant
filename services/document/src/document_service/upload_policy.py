"""Reusable upload metadata and byte-count guards; no route or storage workflow."""

import unicodedata
from enum import StrEnum
from pathlib import PureWindowsPath
from typing import BinaryIO

DEFAULT_UPLOAD_MAX_SIZE_BYTES = 50_000_000


class DocumentUploadFormat(StrEnum):
    PDF = "PDF"
    PPTX = "PPTX"
    DOCX = "DOCX"
    TXT = "TXT"
    MARKDOWN = "Markdown"


UPLOAD_EXTENSION_FORMAT = {
    ".pdf": DocumentUploadFormat.PDF,
    ".pptx": DocumentUploadFormat.PPTX,
    ".docx": DocumentUploadFormat.DOCX,
    ".txt": DocumentUploadFormat.TXT,
    ".md": DocumentUploadFormat.MARKDOWN,
    ".markdown": DocumentUploadFormat.MARKDOWN,
}


class InvalidUploadFilename(ValueError):
    """The original filename cannot safely be retained as display metadata."""


class UnsupportedUploadFormat(ValueError):
    """The original filename extension is outside the accepted format list."""


class UploadTooLarge(ValueError):
    """The actual streamed file content exceeds the configured byte limit."""


class UploadStreamNotRewindable(ValueError):
    """The upload stream cannot be safely validated before persistence."""


def format_for_original_filename(filename: str) -> DocumentUploadFormat:
    if not isinstance(filename, str) or not filename or not filename.strip():
        raise InvalidUploadFilename("A non-empty original filename is required")
    if filename in {".", ".."} or filename.endswith("."):
        raise InvalidUploadFilename("The original filename is invalid")
    if PureWindowsPath(filename).drive or any(
        character in {"/", "\\", "\x00"} or unicodedata.category(character) == "Cc"
        for character in filename
    ):
        raise InvalidUploadFilename("The original filename is invalid")
    _stem, separator, suffix = filename.rpartition(".")
    if not separator or not _stem:
        raise UnsupportedUploadFormat("The file format is not accepted")
    upload_format = UPLOAD_EXTENSION_FORMAT.get(f".{suffix.lower()}")
    if upload_format is None:
        raise UnsupportedUploadFormat("The file format is not accepted")
    return upload_format


class LimitedUploadReader:
    """Count bytes from bounded reads and never return a chunk beyond the limit."""

    def __init__(self, source: BinaryIO, *, maximum_size_bytes: int):
        if type(maximum_size_bytes) is not int or maximum_size_bytes <= 0:
            raise ValueError("The upload limit must be a positive byte count")
        self._source = source
        self._maximum_size_bytes = maximum_size_bytes
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        if type(size) is not int or size <= 0:
            raise ValueError("Upload content must be read in bounded chunks")
        chunk = self._source.read(size)
        if not isinstance(chunk, bytes):
            raise TypeError("Upload streams must return bytes")
        if self.bytes_read + len(chunk) > self._maximum_size_bytes:
            raise UploadTooLarge("The uploaded file exceeds the configured byte limit")
        self.bytes_read += len(chunk)
        return chunk


def validate_actual_upload_size(
    source: BinaryIO,
    *,
    maximum_size_bytes: int,
    chunk_size_bytes: int = 64 * 1024,
) -> int:
    """Measure actual content in bounded chunks, then rewind before storage handles it."""
    if type(chunk_size_bytes) is not int or chunk_size_bytes <= 0:
        raise ValueError("The upload validation chunk size must be positive")
    try:
        source.seek(0)
    except (AttributeError, OSError, ValueError):
        raise UploadStreamNotRewindable("Upload stream must be rewindable for preflight") from None

    reader = LimitedUploadReader(source, maximum_size_bytes=maximum_size_bytes)
    try:
        while reader.read(chunk_size_bytes):
            pass
    except BaseException:
        try:
            source.seek(0)
        except (AttributeError, OSError, ValueError):
            pass
        raise
    try:
        source.seek(0)
    except (AttributeError, OSError, ValueError):
        raise UploadStreamNotRewindable(
            "Upload stream could not be rewound after validation"
        ) from None
    return reader.bytes_read
