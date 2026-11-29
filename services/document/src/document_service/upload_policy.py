"""Reusable upload metadata and byte-count guards; no route or storage workflow."""

import codecs
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from typing import BinaryIO
from xml.etree import ElementTree

DEFAULT_UPLOAD_MAX_SIZE_BYTES = 50_000_000
DEFAULT_OOXML_MAX_ENTRIES = 2_000
DEFAULT_OOXML_MAX_UNCOMPRESSED_BYTES = 250_000_000
DEFAULT_OOXML_MAX_ENTRY_BYTES = 64_000_000
DEFAULT_OOXML_MAX_COMPRESSION_RATIO = 200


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


class InvalidUploadContent(ValueError):
    """The bytes do not match the accepted upload format or container rules."""


@dataclass(frozen=True)
class UploadInspection:
    format: DocumentUploadFormat
    mime_type: str
    size_bytes: int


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


def inspect_upload_content(
    filename: str,
    source: BinaryIO,
    *,
    maximum_size_bytes: int = DEFAULT_UPLOAD_MAX_SIZE_BYTES,
    max_ooxml_entries: int = DEFAULT_OOXML_MAX_ENTRIES,
    max_ooxml_uncompressed_bytes: int = DEFAULT_OOXML_MAX_UNCOMPRESSED_BYTES,
    max_ooxml_entry_bytes: int = DEFAULT_OOXML_MAX_ENTRY_BYTES,
    max_ooxml_compression_ratio: int = DEFAULT_OOXML_MAX_COMPRESSION_RATIO,
) -> UploadInspection:
    upload_format = format_for_original_filename(filename)
    size_bytes = validate_actual_upload_size(
        source,
        maximum_size_bytes=maximum_size_bytes,
    )
    if size_bytes == 0:
        raise InvalidUploadContent("The uploaded file is empty")

    try:
        if upload_format == DocumentUploadFormat.PDF:
            mime_type = _inspect_pdf(source)
        elif upload_format in {DocumentUploadFormat.DOCX, DocumentUploadFormat.PPTX}:
            _inspect_ooxml(
                source,
                upload_format,
                max_entries=max_ooxml_entries,
                max_uncompressed_bytes=max_ooxml_uncompressed_bytes,
                max_entry_bytes=max_ooxml_entry_bytes,
                max_compression_ratio=max_ooxml_compression_ratio,
            )
            mime_type = (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                if upload_format == DocumentUploadFormat.DOCX
                else "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            )
        else:
            _inspect_text(source)
            mime_type = (
                "text/markdown" if upload_format == DocumentUploadFormat.MARKDOWN else "text/plain"
            )
    except (
        OSError,
        UnicodeDecodeError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        ElementTree.ParseError,
    ):
        raise InvalidUploadContent("The uploaded file is not a valid accepted document") from None
    finally:
        try:
            source.seek(0)
        except (AttributeError, OSError, ValueError):
            raise UploadStreamNotRewindable(
                "Upload stream could not be rewound after content inspection"
            ) from None
    return UploadInspection(format=upload_format, mime_type=mime_type, size_bytes=size_bytes)


def _inspect_pdf(source: BinaryIO) -> str:
    source.seek(0)
    if source.read(5) != b"%PDF-":
        raise InvalidUploadContent("PDF signature is invalid")
    source.seek(0, 2)
    length = source.tell()
    source.seek(max(0, length - 1024))
    if b"%%EOF" not in source.read(1024):
        raise InvalidUploadContent("PDF end marker is missing")
    return "application/pdf"


def _inspect_text(source: BinaryIO) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    source.seek(0)
    while chunk := source.read(64 * 1024):
        text = decoder.decode(chunk)
        if any(
            character == "\x00"
            or (unicodedata.category(character) == "Cc" and character not in "\t\n\r\f")
            for character in text
        ):
            raise InvalidUploadContent("Text contains unsupported control characters")
    decoder.decode(b"", final=True)


def _inspect_ooxml(
    source: BinaryIO,
    upload_format: DocumentUploadFormat,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_entry_bytes: int,
    max_compression_ratio: int,
) -> None:
    limits = (max_entries, max_uncompressed_bytes, max_entry_bytes, max_compression_ratio)
    if any(type(limit) is not int or limit <= 0 for limit in limits):
        raise ValueError("OOXML safety limits must be positive integers")
    source.seek(0)
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > max_entries:
            raise InvalidUploadContent("OOXML entry count exceeds the configured limit")
        names: set[str] = set()
        total_uncompressed = 0
        for entry in entries:
            path = PurePosixPath(entry.filename)
            windows_path = PureWindowsPath(entry.filename)
            mode = entry.external_attr >> 16
            if (
                not entry.filename
                or entry.filename in names
                or path.is_absolute()
                or windows_path.is_absolute()
                or windows_path.drive
                or "\\" in entry.filename
                or any(part in {"", ".", ".."} for part in path.parts)
                or stat.S_ISLNK(mode)
                or entry.flag_bits & 0x1
            ):
                raise InvalidUploadContent("OOXML contains an unsafe archive entry")
            names.add(entry.filename)
            total_uncompressed += entry.file_size
            if entry.file_size > max_entry_bytes:
                raise InvalidUploadContent("OOXML entry exceeds the configured size limit")
            if entry.file_size and (
                entry.compress_size == 0
                or entry.file_size / entry.compress_size > max_compression_ratio
            ):
                raise InvalidUploadContent("OOXML compression ratio exceeds the configured limit")
        if total_uncompressed > max_uncompressed_bytes:
            raise InvalidUploadContent("OOXML expands beyond the configured size limit")

        content_types = archive.getinfo("[Content_Types].xml")
        if content_types.file_size > 1_000_000:
            raise InvalidUploadContent("OOXML content type manifest is too large")
        manifest = ElementTree.fromstring(archive.read(content_types))
        if not manifest.tag.endswith("Types"):
            raise InvalidUploadContent("OOXML content type manifest is invalid")
        required_document = (
            "word/document.xml"
            if upload_format == DocumentUploadFormat.DOCX
            else "ppt/presentation.xml"
        )
        if required_document not in names:
            raise InvalidUploadContent("OOXML main document part is missing")
