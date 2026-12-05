from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from document_service.config import Settings
from document_service.upload_policy import (
    DEFAULT_UPLOAD_MAX_SIZE_BYTES,
    DocumentUploadFormat,
    InvalidUploadContent,
    InvalidUploadFilename,
    UnsupportedUploadFormat,
    UploadStreamNotRewindable,
    UploadTooLarge,
    format_for_original_filename,
    inspect_upload_content,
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


def test_malware_scanner_configuration_is_bounded_and_requires_an_originless_host():
    settings = Settings(
        malware_scanner_host=" clamav ",
        malware_scanner_port=3310,
        malware_scanner_connect_timeout_seconds=2,
        malware_scanner_read_timeout_seconds=120,
        _env_file=None,
    )
    assert settings.malware_scanner_host == "clamav"
    assert settings.malware_scanner_port == 3310
    with pytest.raises(ValueError, match="hostname or IP"):
        Settings(malware_scanner_host="http://clamav:3310", _env_file=None)
    with pytest.raises(ValueError):
        Settings(malware_scanner_read_timeout_seconds=float("inf"), _env_file=None)


def test_upload_size_preflight_fails_closed_for_nonrewindable_streams():
    class NonRewindable:
        def read(self, _size):
            return b"content"

        def seek(self, _position):
            raise OSError("not seekable")

    with pytest.raises(UploadStreamNotRewindable):
        validate_actual_upload_size(NonRewindable(), maximum_size_bytes=50)


def test_content_inspection_checks_pdf_signature_and_uses_canonical_mime():
    source = BytesIO(b"%PDF-1.7\nexample\n%%EOF")
    inspected = inspect_upload_content("lesson.pdf", source, maximum_size_bytes=64)
    assert inspected.mime_type == "application/pdf"
    assert inspected.size_bytes == len(source.getvalue())
    with pytest.raises(InvalidUploadContent):
        inspect_upload_content("lesson.pdf", BytesIO(b"not a pdf"), maximum_size_bytes=64)


def test_content_inspection_accepts_utf8_markdown_and_rejects_binary_text():
    inspected = inspect_upload_content(
        "bài học.md", BytesIO("Tiêu đề\n".encode()), maximum_size_bytes=128
    )
    assert inspected.mime_type == "text/markdown"
    assert inspected.format.value == "Markdown"
    with pytest.raises(InvalidUploadContent):
        inspect_upload_content("notes.txt", BytesIO(b"text\x00binary"), maximum_size_bytes=128)
    with pytest.raises(InvalidUploadContent):
        inspect_upload_content("notes.txt", BytesIO(b"\xff"), maximum_size_bytes=128)


def test_ooxml_content_inspection_requires_expected_main_part_and_safe_entries():
    good = BytesIO()
    with ZipFile(good, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>',
        )
        archive.writestr("word/document.xml", "<document />")
    inspected = inspect_upload_content("lesson.docx", good, maximum_size_bytes=4096)
    assert inspected.mime_type.endswith("wordprocessingml.document")

    traversal = BytesIO()
    with ZipFile(traversal, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
        archive.writestr("../word/document.xml", "<document />")
    with pytest.raises(InvalidUploadContent):
        inspect_upload_content("lesson.docx", traversal, maximum_size_bytes=4096)


def test_ooxml_content_inspection_rejects_non_archive_content():
    with pytest.raises(InvalidUploadContent):
        inspect_upload_content(
            "lesson.pptx", BytesIO(b"not an OOXML archive"), maximum_size_bytes=4096
        )


def test_cloud_run_requires_on_demand_scanner_and_persistent_signature_bucket():
    with pytest.raises(ValueError, match="on-demand scanning and GCS signatures"):
        Settings(
            cloud_run_iam_auth_enabled=True,
            storage_backend="gcs",
            gcs_bucket_name="documents",
        )
    configured = Settings(
        cloud_run_iam_auth_enabled=True,
        storage_backend="gcs",
        gcs_bucket_name="documents",
        malware_scanner_mode="on_demand",
        malware_signatures_bucket="security",
    )
    assert configured.malware_signatures_bucket == "security"
