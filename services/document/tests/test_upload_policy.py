from io import BytesIO

import pytest

from document_service.config import Settings
from document_service.upload_policy import (
    DEFAULT_UPLOAD_MAX_SIZE_BYTES,
    DocumentUploadFormat,
    InvalidUploadFilename,
    UnsupportedUploadFormat,
    UploadStreamNotRewindable,
    UploadTooLarge,
    format_for_original_filename,
    validate_actual_upload_size,
)


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("Bài học toán.pdf", DocumentUploadFormat.PDF),
        ("lesson.pptx", DocumentUploadFormat.PPTX),
        ("lesson.docx", DocumentUploadFormat.DOCX),
        ("notes.txt", DocumentUploadFormat.TXT),
        ("Tóm tắt.md", DocumentUploadFormat.MARKDOWN),
        ("Tóm tắt.markdown", DocumentUploadFormat.MARKDOWN),
        ("课程笔记.md", DocumentUploadFormat.MARKDOWN),
    ],
)
def test_filename_format_keeps_unicode_and_maps_only_accepted_formats(filename, expected):
    assert format_for_original_filename(filename) is expected


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "  ",
        ".",
        "..",
        "C:file.pdf",
        "folder\\file.pdf",
        "folder/file.pdf",
        "bad\x00.pdf",
        "bad\nname.pdf",
        "file.exe",
    ],
)
def test_filename_validation_rejects_paths_controls_and_unsupported_extensions(filename):
    expected = UnsupportedUploadFormat if filename == "file.exe" else InvalidUploadFilename
    with pytest.raises(expected):
        format_for_original_filename(filename)


def test_upload_limit_counts_actual_streamed_bytes_and_preserves_stream_ownership():
    source = BytesIO(b"12345")
    source.seek(2)
    assert validate_actual_upload_size(source, maximum_size_bytes=5, chunk_size_bytes=2) == 5
    assert source.tell() == 0
    assert not source.closed

    oversized_source = BytesIO(b"123456")
    with pytest.raises(UploadTooLarge):
        validate_actual_upload_size(oversized_source, maximum_size_bytes=5, chunk_size_bytes=3)
    assert oversized_source.tell() == 0
    assert not oversized_source.closed


def test_upload_size_default_is_decimal_megabytes_and_configurable():
    assert DEFAULT_UPLOAD_MAX_SIZE_BYTES == 50_000_000
    assert Settings(_env_file=None).max_upload_size_bytes == 50_000_000
    assert (
        Settings(max_upload_size_bytes=1_234_567, _env_file=None).max_upload_size_bytes == 1_234_567
    )
    with pytest.raises(ValueError):
        Settings(max_upload_size_bytes=0, _env_file=None)


def test_upload_size_preflight_fails_closed_for_nonrewindable_streams():
    class NonRewindable:
        def read(self, _size):
            return b"content"

        def seek(self, _position):
            raise OSError("not seekable")

    with pytest.raises(UploadStreamNotRewindable):
        validate_actual_upload_size(NonRewindable(), maximum_size_bytes=50)
