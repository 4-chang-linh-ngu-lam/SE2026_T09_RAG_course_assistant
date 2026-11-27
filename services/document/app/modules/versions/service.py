import json
import re
from html.parser import HTMLParser
from collections.abc import Sequence
from datetime import datetime
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.common.audit import AuditMetadata, record_audit
from app.common.config import Settings
from app.common.core_client import CoreUser
from app.common.db import transaction, utc_now
from app.common.errors import AppError
from app.common.outbox import record_outbox_event
from app.common.storage import StorageBackend, staged_upload
from app.modules.library.public import ValidatedFile, require_owned_document, validate_upload
from app.modules.versions.models import DocumentVersion
from app.modules.versions.repository import (
    get_serving_version,
    get_version_by_id,
    get_version_by_number,
    list_versions,
    next_version_number,
)
from app.modules.versions.schemas import DocumentVersionDTO, ReaderProjection


def version_dto(version: DocumentVersion, serving: DocumentVersion | None) -> DocumentVersionDTO:
    dto = DocumentVersionDTO.model_validate(version)
    if serving is not None and version.processing_status == "SUCCESS":
        dto.is_serving = version.version_number == serving.version_number
        dto.is_superseded = version.version_number < serving.version_number
    return dto


def list_versions_with_derived_state(
    session: Session, document_id: UUID
) -> list[DocumentVersionDTO]:
    versions = list_versions(session, document_id)
    serving = next(
        (version for version in versions if version.processing_status == "SUCCESS"), None
    )
    return [version_dto(version, serving) for version in versions]


def select_viewing_version(
    session: Session, document_id: UUID, serving: DocumentVersion, version_number: int | None
) -> DocumentVersion:
    if version_number is None or version_number == serving.version_number:
        return serving
    version = get_version_by_number(session, document_id, version_number)
    if version is None or version.processing_status != "SUCCESS":
        raise AppError(404)
    return version


def source_storage_key(document_id: UUID, version_id: UUID) -> str:
    return f"source/{document_id}/{version_id}"


def create_pending_version(
    session: Session,
    *,
    document_id: UUID,
    version_id: UUID,
    version_number: int,
    file: ValidatedFile,
    storage_key: str,
    source_sha256: str,
) -> DocumentVersion:
    version = DocumentVersion(
        id=version_id,
        document_id=document_id,
        version_number=version_number,
        original_filename=file.filename,
        file_type=file.file_type,
        mime_type=file.mime_type,
        file_size_bytes=file.size_bytes,
        source_sha256=source_sha256,
        storage_key=storage_key,
        page_count=file.page_count,
        processing_status="PENDING",
    )
    session.add(version)
    session.flush()
    return version


def upload_version(
    session: Session,
    storage: StorageBackend,
    config: Settings,
    actor: CoreUser,
    document_id: UUID,
    upload: UploadFile,
    correlation_id: UUID,
) -> DocumentVersionDTO:
    require_owned_document(session, document_id, actor)
    file = validate_upload(upload, config)
    version_id = uuid4()
    key = source_storage_key(document_id, version_id)
    with (
        staged_upload(storage, key, upload.file, expected_sha256=file.sha256) as checksum,
        transaction(session),
    ):
        document = require_owned_document(session, document_id, actor, lock=True)
        version = create_pending_version(
            session,
            document_id=document_id,
            version_id=version_id,
            version_number=next_version_number(session, document_id),
            file=file,
            storage_key=key,
            source_sha256=checksum,
        )
        document.format = file.file_type
        document.updated_at = utc_now()
        record_audit(
            session,
            school_id=document.school_id,
            actor_id=actor.id,
            action="DOCUMENT_VERSION_UPLOADED",
            target_type="document_version",
            target_id=version.id,
            correlation_id=correlation_id,
            metadata=AuditMetadata(version_number=version.version_number),
        )
        return version_dto(version, get_serving_version(session, document_id))


def read_canonical(storage: StorageBackend, version: DocumentVersion) -> tuple[bytes, dict]:
    key, digest = version.canonical_storage_key, version.canonical_sha256
    schema_version = version.canonical_schema_version
    if not key or not digest or not schema_version:
        raise AppError(409, "Phiên bản chưa có dữ liệu đọc.")
    try:
        raw = storage.read_bytes(key, expected_sha256=digest)
        artifact = json.loads(raw)
        if not isinstance(artifact, dict) or artifact.get("schema_version") != schema_version:
            raise ValueError
        return raw, artifact
    except FileNotFoundError as exc:
        raise AppError(409, "Phiên bản chưa có dữ liệu đọc.") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise AppError(503) from exc


def record_version_published(
    session: Session, version: DocumentVersion, school_id: UUID, published_at: datetime
) -> None:
    record_outbox_event(
        session,
        "document.version.published",
        version.document_id,
        version.version_number,
        {
            "school_id": school_id,
            "document_id": version.document_id,
            "version_id": version.id,
            "version_number": version.version_number,
            "canonical_schema_version": version.canonical_schema_version,
            "canonical_sha256": version.canonical_sha256,
            "acceptance_mode": version.acceptance_mode,
            "published_at": published_at,
        },
    )


def accept_version(
    session: Session,
    storage: StorageBackend,
    actor: CoreUser,
    document_id: UUID,
    version_id: UUID,
    correlation_id: UUID,
) -> DocumentVersionDTO:
    with transaction(session):
        document = require_owned_document(session, document_id, actor, lock=True)
        version = get_version_by_id(session, document_id, version_id, lock=True)
        if version is None:
            raise AppError(404)
        if version.processing_status != "NEEDS_REVIEW":
            raise AppError(409, "Chỉ có thể chấp nhận phiên bản đang ở trạng thái cần rà soát.")
        if not load_reader_projection(storage, version).pages:
            raise AppError(409, "Phiên bản chưa có dữ liệu đọc.")
        now = utc_now()
        version.processing_status = "SUCCESS"
        version.acceptance_mode = "OWNER_ACCEPTED"
        version.accepted_by_user_id = actor.id
        version.accepted_at = version.updated_at = document.updated_at = now
        record_audit(
            session,
            school_id=document.school_id,
            actor_id=actor.id,
            action="DOCUMENT_VERSION_ACCEPTED",
            target_type="document_version",
            target_id=version.id,
            correlation_id=correlation_id,
            metadata=AuditMetadata(version_number=version.version_number),
        )
        record_version_published(session, version, document.school_id, now)
    return version_dto(version, get_serving_version(session, document_id))


def retry_version(
    session: Session, actor: CoreUser, document_id: UUID, version_id: UUID, correlation_id: UUID
) -> DocumentVersionDTO:
    with transaction(session):
        document = require_owned_document(session, document_id, actor, lock=True)
        version = get_version_by_id(session, document_id, version_id, lock=True)
        if version is None:
            raise AppError(404)
        if version.processing_status != "FAILED":
            raise AppError(409, "Chỉ có thể thử lại phiên bản xử lý thất bại.")
        version.processing_status = "PENDING"
        version.available_at = version.updated_at = utc_now()
        version.error_code = version.error_message = version.review_summary_json = None
        record_audit(
            session,
            school_id=document.school_id,
            actor_id=actor.id,
            action="DOCUMENT_VERSION_RETRIED",
            target_type="document_version",
            target_id=version.id,
            correlation_id=correlation_id,
            metadata=AuditMetadata(version_number=version.version_number),
        )
    return version_dto(version, get_serving_version(session, document_id))


def load_canonical_artifact(storage: StorageBackend, version: DocumentVersion) -> bytes:
    raw, _ = read_canonical(storage, version)
    return raw


def load_reader_projection(storage: StorageBackend, version: DocumentVersion) -> ReaderProjection:
    _, artifact = read_canonical(storage, version)
    try:
        return project_canonical(artifact, version.file_type)
    except (KeyError, TypeError, AttributeError, ValidationError, ValueError) as exc:
        raise AppError(503) from exc


def canonical_page_number(page: dict) -> int:
    number = page.get("page_number")
    if number is None:
        number = page.get("page_id")
    if type(number) is not int:
        raise TypeError
    if number < 1:
        raise ValueError
    return number


def project_canonical(artifact: dict, file_type: str) -> ReaderProjection:
    if "reader_pages" in artifact:
        return ReaderProjection(pages=artifact["reader_pages"], outline=artifact.get("outline", []))

    pages = []
    outline = []
    for page in artifact["pages"]:
        page_number = canonical_page_number(page)
        label = f"Trang chiếu {page_number}" if file_type == "PPTX" else f"Trang {page_number}"
        paragraphs = []
        formulas = []
        for block in page["blocks"]:
            if block.get("excluded") or block.get("excluded_from_content"):
                continue
            text = (block.get("text") or block.get("markdown") or "").strip()
            block_type = block.get("type") or block.get("block_type")
            if text:
                paragraphs.append(text)
                if block_type in {"Heading", "SectionHeader", "Title"}:
                    outline.append(
                        {
                            "id": block.get("block_id") or f"{page_number}-{len(outline) + 1}",
                            "label": text,
                            "page_number": page_number,
                        }
                    )
            formulas.extend(block.get("latex") or [])
        pages.append(
            {
                "page_number": page_number,
                "title": page.get("title") or label,
                "paragraphs": paragraphs,
                "formulas": formulas,
            }
        )
    return ReaderProjection(pages=pages, outline=artifact.get("outline", outline))


def open_original(storage: StorageBackend, version: DocumentVersion) -> BinaryIO:
    try:
        return storage.open_stream(version.storage_key)
    except (OSError, ValueError) as exc:
        raise AppError(503) from exc


_SKIPPED_BLOCK_TYPES = frozenset({
    "PageHeader",
    "PageFooter",
    "PageNumber",
    "Picture",
    "PictureGroup",
    "Diagram",
    "Chart",
})
_HEADING_BLOCK_TYPES = frozenset({"Heading", "SectionHeader", "Title"})


_FORMULA_BLOCK_TYPES = frozenset({"Equation", "Formula"})
_TABLE_BLOCK_TYPES = frozenset({"Table"})
_GFM_DELIMITER = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_MATH_ENVIRONMENTS = (
    "equation",
    "align",
    "alignat",
    "gather",
    "multline",
    "flalign",
    "eqnarray",
    "displaymath",
    "math",
    "split",
    "cases",
)
_MATH_ENV = re.compile(
    r"^\\begin\{(?P<env>" + "|".join(_MATH_ENVIRONMENTS) + r")(?P<star>\*?)\}"
    r"([\s\S]+?)\\end\{(?P=env)(?P=star)\}$"
)
_BLANK_LINE = re.compile(r"\n[ \t]*\r?\n")


class _HtmlTable(HTMLParser):
    """Rows of a single plain HTML table; any span or nested table is unsupported."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.cell: list[str] | None = None
        self.tables = 0
        self.unsupported = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.tables += 1
        elif tag == "tr":
            self.rows.append([])
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")
        elif tag in {"td", "th"}:
            spans = {name: value for name, value in attrs if name in {"colspan", "rowspan"}}
            if any((value or "1").strip() != "1" for value in spans.values()) or not self.rows:
                self.unsupported = True
            self.cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.cell is not None and self.rows:
            self.rows[-1].append(" ".join("".join(self.cell).split()).replace("|", "\\|"))
            self.cell = None

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)


def _html_table_markdown(html: str) -> str:
    """A GFM pipe table for a plain HTML table, or "" to keep the block's text."""
    parser = _HtmlTable()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, ValueError):
        return ""
    rows = [row for row in parser.rows if row]
    if (parser.unsupported or parser.tables != 1 or len(rows) < 2
            or len({len(row) for row in rows}) != 1 or not any(rows[0])):
        return ""
    lines = ["| " + " | ".join(row) + " |" for row in rows]
    lines.insert(1, "| " + " | ".join("---" for _ in rows[0]) + " |")
    return "\n".join(lines)


def _structured_markdown(block: dict[str, Any]) -> str:
    """The block's Markdown when it keeps structure that `text` flattens.

    Display formulas keep their `$$` delimiters (chunking then treats them as
    atoms) and tables keep their rows (row-split under a repeated header).
    Anything else, or a structure that does not parse, keeps `text`.
    """
    markdown = block.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        return ""
    value = markdown.strip()
    block_type = block.get("type") or block.get("block_type")
    if block_type in _FORMULA_BLOCK_TYPES:
        for left, right in (("$$", "$$"), ("\\[", "\\]")):
            if (value.startswith(left) and value.endswith(right) and len(value) > 4
                    and value[2:-2].strip() and left not in value[2:-2] and right not in value[2:-2]
                    and not _BLANK_LINE.search(value)):
                return value
        env_match = _MATH_ENV.fullmatch(value)
        if env_match:
            closing = f"\\end{{{env_match['env']}{env_match['star']}}}"
            body = env_match.group(3)
            if body.strip() and closing not in body and not _BLANK_LINE.search(value):
                return value
        return ""
    if block_type in _TABLE_BLOCK_TYPES:
        if value.lower().startswith("<table"):
            return _html_table_markdown(value)
        lines = value.splitlines()
        if len(lines) >= 3 and "|" in lines[0] and _GFM_DELIMITER.match(lines[1]):
            return value
    return ""


def _canonical_block_text(block: dict[str, Any]) -> str:
    if (
        not isinstance(block, dict)
        or block.get("excluded")
        or block.get("excluded_from_content")
        or block.get("held")
        or block.get("retrieval_eligible") is False
        or (block.get("type") or block.get("block_type")) in _SKIPPED_BLOCK_TYPES
    ):
        return ""
    structured = _structured_markdown(block)
    if structured:
        return structured
    raw = block.get("text") or block.get("markdown") or ""
    return raw.strip() if isinstance(raw, str) else ""


def _heading_level(block: dict[str, Any]) -> int | None:
    for key in ("heading_level", "level"):
        value = block.get(key)
        if type(value) is int and 1 <= value <= 6:
            return value
    if (block.get("type") or block.get("block_type")) == "Title":
        return 1
    return None


def _canonical_block_meta(block: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(block, dict):
        return None
    meta: dict[str, Any] = {}
    block_id = block.get("block_id")
    if isinstance(block_id, str) and block_id:
        meta["block_id"] = block_id
    bbox = block.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        meta["bbox"] = list(bbox)
    return meta or None


def _format_canonical_heading(text: str, level: int | None = None) -> tuple[str, str | None]:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if collapsed.startswith("#"):
        title = collapsed.lstrip("#").strip()
        if title:
            return collapsed, title
        return "", None
    depth = level if type(level) is int and 1 <= level <= 6 else 2
    return f"{'#' * depth} {collapsed}", collapsed


def _format_canonical_block(block: dict[str, Any]) -> tuple[str, str | None]:
    text = _canonical_block_text(block)
    if not text:
        return "", None
    block_type = block.get("type") or block.get("block_type")
    if block_type in _HEADING_BLOCK_TYPES:
        return _format_canonical_heading(text, _heading_level(block))
    return text, None


# Must stay identical to services/rag/indexing/canonical_text.py: the AI index
# is built from that projection and its source spans are resolved here. A held
# heading whose only hold reasons are unverified/low-score OCR is kept as a
# section heading (metadata, never body) when eligible body text follows it.
_CONTEXT_HEADING_REASONS = frozenset({
    "LOW_CONFIDENCE",
    "UNVERIFIED_SOURCE",
    "OCR_REGION_DISAGREEMENT",
    "STRUCTURED_BUDGET_EXHAUSTED",
})
_CONTEXT_HEADING_MAX_CHARS = 160


def _canonical_context_heading(block: dict[str, Any]) -> str:
    if (
        not isinstance(block, dict)
        or block.get("held") is not True
        or block.get("excluded")
        or block.get("excluded_from_content")
        or block.get("retrieval_eligible") is False
        or (block.get("type") or block.get("block_type")) not in _HEADING_BLOCK_TYPES
    ):
        return ""
    reasons = block.get("hold_reasons")
    if not isinstance(reasons, list) or not reasons or not set(reasons) <= _CONTEXT_HEADING_REASONS:
        return ""
    raw = block.get("text")
    text = raw.strip() if isinstance(raw, str) else ""
    if not text or len(text) > _CONTEXT_HEADING_MAX_CHARS or "\\" in text or "$" in text:
        return ""
    return text if any(c.isalpha() for c in text) else ""


def _canonical_body_follows(blocks: list[Any], start: int) -> bool:
    for block in blocks[start:]:
        if isinstance(block, dict) and (block.get("type") or block.get("block_type")) in _HEADING_BLOCK_TYPES:
            return False
        if _canonical_block_text(block):
            return True
    return False


def _extract_canonical_pages(
    artifact: dict[str, Any],
) -> list[tuple[int, list[tuple[str, str | None, dict[str, Any] | None]]]]:
    if not isinstance(artifact, dict):
        return []
    reader_pages = artifact.get("reader_pages")
    if isinstance(reader_pages, list):
        extracted: list[tuple[int, list[tuple[str, str | None, dict[str, Any] | None]]]] = []
        for idx, page in enumerate(reader_pages, 1):
            if not isinstance(page, dict):
                continue
            num = page.get("page_number")
            if type(num) is not int or num < 1:
                num = page.get("page_id")
            if type(num) is not int or num < 1:
                num = idx
            entries = [
                (clean, None, None)
                for p in (page.get("paragraphs") or [])
                if isinstance(p, str) and (clean := p.strip())
            ]
            if entries:
                extracted.append((num, entries))
        return extracted

    pages = artifact.get("pages")
    if not isinstance(pages, list):
        return []
    extracted = []
    for idx, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        num = page.get("page_number")
        if type(num) is not int or num < 1:
            num = page.get("page_id")
        if type(num) is not int or num < 1:
            num = idx
        entries = []
        blocks = page.get("blocks") or []
        for index, block in enumerate(blocks):
            formatted, heading = _format_canonical_block(block)
            if (
                not formatted
                and (context := _canonical_context_heading(block))
                and _canonical_body_follows(blocks, index + 1)
            ):
                formatted, heading = _format_canonical_heading(context, _heading_level(block))
            if formatted:
                entries.append((formatted, heading, _canonical_block_meta(block)))
        if entries:
            extracted.append((num, entries))
    return extracted


def locate_spans_in_canonical(
    artifact: dict[str, Any],
    spans: Sequence[tuple[int, int]],
    file_type: str = "PDF",
    *,
    include_block: bool = False,
) -> dict[str, Any] | None:
    """Resolve character spans in projected Markdown back to page/slide and section."""
    if not spans:
        return None
    first = spans[0]
    if len(first) != 2:
        return None
    anchor, span_end = first[0], first[1]
    if type(anchor) is not int or type(span_end) is not int or anchor < 0 or span_end <= anchor:
        return None

    page_ranges: list[dict[str, Any]] = []
    cursor = 0
    has_parts = False
    for page_num, entries in _extract_canonical_pages(artifact):
        if not entries:
            continue
        if has_parts:
            cursor += 2
        has_parts = True
        page_start = cursor
        sections: list[dict[str, Any]] = []
        block_entries: list[dict[str, Any]] = []
        for idx, (formatted, heading_title, block_meta) in enumerate(entries):
            if idx > 0:
                cursor += 2
            block_start = cursor
            cursor += len(formatted)
            block_end = cursor
            if heading_title:
                sections.append({"start": block_start, "end": block_end, "title": heading_title})
            if block_meta:
                block_entries.append({"start": block_start, "end": block_end, **block_meta})
        page_ranges.append(
            {
                "page": page_num,
                "start": page_start,
                "end": cursor,
                "sections": sections,
                "blocks": block_entries,
            }
        )

    if not page_ranges:
        return None
    matched: dict[str, Any] | None = None
    for entry in page_ranges:
        if entry["start"] <= anchor < entry["end"] or (
            anchor == entry["end"] and span_end == entry["end"]
        ):
            matched = entry
            break
    if matched is None:
        for entry in page_ranges:
            if max(entry["start"], anchor) < min(entry["end"], span_end):
                matched = entry
                break
    if matched is None and page_ranges[0]["start"] <= anchor <= page_ranges[-1]["end"]:
        for entry in page_ranges:
            if entry["start"] <= anchor:
                matched = entry
            else:
                break
    if matched is None:
        return None

    section: str | None = None
    for entry in page_ranges:
        for sec in entry["sections"]:
            if sec["start"] <= anchor:
                section = sec["title"]

    key = "slide" if file_type == "PPTX" else "page"
    location: dict[str, Any] = {key: matched["page"]}
    if section:
        location["section"] = section
    if include_block:
        matched_blocks = matched.get("blocks") or []
        block_match = next(
            (
                b
                for b in matched_blocks
                if b["start"] <= anchor < b["end"] or (anchor == b["end"] and span_end == b["end"])
            ),
            None,
        )
        if block_match is None:
            block_match = next(
                (b for b in matched_blocks if max(b["start"], anchor) < min(b["end"], span_end)),
                None,
            )
        if block_match is not None:
            if "block_id" in block_match:
                location["block_id"] = block_match["block_id"]
            if "bbox" in block_match:
                location["bbox"] = block_match["bbox"]
    return location
