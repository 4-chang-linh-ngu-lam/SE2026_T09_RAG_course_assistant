import json
import re
from contextlib import suppress
from datetime import datetime
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.common.audit import AuditMetadata, record_audit
from app.common.config import Settings
from app.common.core_client import CoreUser
from app.common.db import transaction, utc_now
from app.common.errors import AppError
from app.common.outbox import record_outbox_event
from app.common.storage import StorageBackend, staged_upload
from app.common.upload_security import MalwareScanner, scan_upload
from app.modules.library.public import ValidatedFile, require_owned_document, validate_upload
from app.modules.versions.models import DocumentVersion
from app.modules.versions.projection import (
    SKIPPED_BLOCK_TYPES,
    canonical_tutor_coverage,
    raw_block_readable_text,
)
from app.modules.versions.repository import (
    get_serving_version,
    get_version_by_id,
    get_version_by_number,
    list_versions,
    next_version_number,
)
from app.modules.versions.schemas import DocumentVersionDTO, ReaderProjection, TutorCoverageDTO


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
    scanner: MalwareScanner,
) -> DocumentVersionDTO:
    require_owned_document(session, document_id, actor)
    file = validate_upload(upload, config)
    scan_upload(scanner, upload, file)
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


def _apply_block_review_approval(
    artifact: dict[str, Any],
    *,
    actor_id: UUID,
    now: datetime,
    approve_held_blocks: bool = False,
    approved_block_ids: list[str] | None = None,
) -> int:
    target_ids: set[str] | None = None
    if approved_block_ids is not None:
        cleaned = [
            bid.strip()
            for bid in approved_block_ids
            if isinstance(bid, str) and bid.strip()
        ]
        if len(cleaned) != len(approved_block_ids) or not cleaned:
            raise AppError(422, "Danh sách mã đoạn cần xác nhận không hợp lệ.")
        target_ids = set(cleaned)

    pages = artifact.get("pages")
    if not isinstance(pages, list):
        if target_ids is not None:
            raise AppError(422, "Một hoặc nhiều đoạn được chọn không tồn tại.")
        return 0

    matched_ids: set[str] = set()
    to_approve: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        for block in page.get("blocks") or []:
            if (
                not isinstance(block, dict)
                or block.get("excluded")
                or block.get("excluded_from_content")
                or (block.get("type") or block.get("block_type")) in SKIPPED_BLOCK_TYPES
                or not block.get("held")
                or not raw_block_readable_text(block)
            ):
                continue
            bid = block.get("block_id")
            if approve_held_blocks:
                to_approve.append(block)
                if isinstance(bid, str) and bid:
                    matched_ids.add(bid)
            elif target_ids is not None and isinstance(bid, str) and bid in target_ids:
                matched_ids.add(bid)
                to_approve.append(block)

    if target_ids is not None and not target_ids <= matched_ids:
        raise AppError(
            422,
            "Một hoặc nhiều đoạn được chọn không tồn tại hoặc không ở trạng thái cần rà soát.",
        )

    newly_approved = 0
    for block in to_approve:
        if block.get("review_approved") is not True:
            block["review_approved"] = True
            newly_approved += 1

    if newly_approved > 0:
        artifact["review_approval"] = {
            "approved_by_user_id": str(actor_id),
            "approved_at": now.isoformat(),
            "scope": "all_held" if approve_held_blocks else "selected_blocks",
            "approved_block_count": newly_approved,
        }
    return newly_approved


def _save_updated_canonical(
    storage: StorageBackend, version: DocumentVersion, artifact: dict[str, Any]
) -> str:
    if not version.canonical_storage_key:
        raise AppError(409, "Phiên bản chưa có dữ liệu đọc.")
    payload = json.dumps(artifact, ensure_ascii=False).encode("utf-8")
    new_key = f"canonical/{version.document_id}/{version.id}/{uuid4().hex}.json"
    try:
        checksum = storage.save_bytes(new_key, payload)
    except OSError as exc:
        raise AppError(503) from exc
    version.canonical_storage_key = new_key
    version.canonical_sha256 = checksum
    return new_key


def accept_version(
    session: Session,
    storage: StorageBackend,
    actor: CoreUser,
    document_id: UUID,
    version_id: UUID,
    correlation_id: UUID,
    *,
    approve_held_blocks: bool = False,
    approved_block_ids: list[str] | None = None,
) -> DocumentVersionDTO:
    written_canonical_key: str | None = None
    try:
        with transaction(session):
            document = require_owned_document(session, document_id, actor, lock=True)
            version = get_version_by_id(session, document_id, version_id, lock=True)
            if version is None:
                raise AppError(404)
            if version.processing_status != "NEEDS_REVIEW":
                raise AppError(409, "Chỉ có thể chấp nhận phiên bản đang ở trạng thái cần rà soát.")
            _, artifact = read_canonical(storage, version)
            try:
                projection = project_canonical(artifact, version.file_type)
            except (KeyError, TypeError, AttributeError, ValidationError, ValueError) as exc:
                raise AppError(503) from exc
            if not projection.pages:
                raise AppError(409, "Phiên bản chưa có dữ liệu đọc.")
            now = utc_now()
            if approve_held_blocks or approved_block_ids is not None:
                approved_count = _apply_block_review_approval(
                    artifact,
                    actor_id=actor.id,
                    now=now,
                    approve_held_blocks=approve_held_blocks,
                    approved_block_ids=approved_block_ids,
                )
                if approved_count > 0:
                    written_canonical_key = _save_updated_canonical(storage, version, artifact)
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
            session.flush()
            dto = version_dto(version, get_serving_version(session, document_id))
            dto.tutor_coverage = TutorCoverageDTO.model_validate(canonical_tutor_coverage(artifact))
    except Exception as exc:
        if written_canonical_key is not None and (
            not isinstance(exc, DBAPIError) or not exc.connection_invalidated
        ):
            with suppress(OSError):
                storage.delete(written_canonical_key)
        raise
    return dto


def get_version_tutor_coverage(
    session: Session,
    storage: StorageBackend,
    actor: CoreUser,
    document_id: UUID,
    version_id: UUID,
) -> TutorCoverageDTO:
    require_owned_document(session, document_id, actor)
    version = get_version_by_id(session, document_id, version_id)
    if version is None:
        raise AppError(404)
    _, artifact = read_canonical(storage, version)
    return TutorCoverageDTO.model_validate(canonical_tutor_coverage(artifact))


def get_version_preview(
    session: Session,
    storage: StorageBackend,
    actor: CoreUser,
    document_id: UUID,
    version_id: UUID,
) -> dict[str, Any]:
    document = require_owned_document(session, document_id, actor)
    version = get_version_by_id(session, document_id, version_id)
    if version is None:
        raise AppError(404)
    if version.processing_status not in {"NEEDS_REVIEW", "SUCCESS"}:
        raise AppError(409, code="VERSION_NOT_PREVIEWABLE")
    _, artifact = read_canonical(storage, version)
    review_summary = version.review_summary_json if isinstance(version.review_summary_json, dict) else {}
    flagged_pages = [
        int(p) for p in (review_summary.get("flagged_pages") or []) if isinstance(p, int)
    ]
    flagged_set = set(flagged_pages)
    pages_out: list[dict[str, Any]] = []
    for raw_page in artifact.get("pages") or []:
        if not isinstance(raw_page, dict):
            continue
        page_num = canonical_page_number(raw_page)
        blocks_out: list[dict[str, Any]] = []
        for idx, blk in enumerate(raw_page.get("blocks") or []):
            if not isinstance(blk, dict):
                continue
            text = (
                blk.get("text")
                or blk.get("markdown")
                or blk.get("latex")
                or blk.get("caption")
                or ""
            )
            if not isinstance(text, str):
                text = str(text)
            text = text.strip()
            held = bool(blk.get("held")) or (
                isinstance(blk.get("publish_status"), str)
                and blk.get("publish_status", "").lower() in {"held", "review", "needs_review"}
            )
            review_approved = blk.get("review_approved") is True
            confidence = blk.get("confidence")
            if not isinstance(confidence, (int, float)):
                confidence = None
            reason = blk.get("hold_reason") or blk.get("review_reason") or None
            if reason is not None and not isinstance(reason, str):
                reason = str(reason)
            if not text and not held:
                continue
            blocks_out.append(
                {
                    "block_id": str(blk.get("id") or blk.get("block_id") or f"p{page_num}-b{idx}"),
                    "kind": str(blk.get("type") or blk.get("kind") or "text"),
                    "text": text,
                    "held": held,
                    "review_approved": review_approved,
                    "confidence": float(confidence) if confidence is not None else None,
                    "review_reason": reason,
                }
            )
        pages_out.append(
            {
                "page_number": page_num,
                "flagged": page_num in flagged_set or any(b["held"] and not b["review_approved"] for b in blocks_out),
                "blocks": blocks_out,
            }
        )
    return {
        "document_id": str(document.id),
        "version_id": str(version.id),
        "version_number": version.version_number,
        "title": document.title,
        "format": version.file_type,
        "processing_status": version.processing_status,
        "total_pages": len(pages_out) or (version.page_count or 1),
        "flagged_pages": flagged_pages,
        "pages": pages_out,
    }


def approve_version_blocks(
    session: Session,
    storage: StorageBackend,
    actor: CoreUser,
    document_id: UUID,
    version_id: UUID,
    correlation_id: UUID,
    *,
    approve_held_blocks: bool = False,
    approved_block_ids: list[str] | None = None,
) -> DocumentVersionDTO:
    if not approve_held_blocks and approved_block_ids is None:
        raise AppError(
            422, "Vui lòng chọn ít nhất một đoạn hoặc xác nhận toàn bộ đoạn cần rà soát."
        )
    written_canonical_key: str | None = None
    try:
        with transaction(session):
            document = require_owned_document(session, document_id, actor, lock=True)
            version = get_version_by_id(session, document_id, version_id, lock=True)
            if version is None:
                raise AppError(404)
            if version.processing_status not in {"NEEDS_REVIEW", "SUCCESS"}:
                raise AppError(409, "Chỉ có thể xác nhận đoạn trên phiên bản đã có dữ liệu đọc.")
            _, artifact = read_canonical(storage, version)
            now = utc_now()
            approved_count = _apply_block_review_approval(
                artifact,
                actor_id=actor.id,
                now=now,
                approve_held_blocks=approve_held_blocks,
                approved_block_ids=approved_block_ids,
            )
            if approved_count > 0:
                written_canonical_key = _save_updated_canonical(storage, version, artifact)
                version.updated_at = document.updated_at = now
            record_audit(
                session,
                school_id=document.school_id,
                actor_id=actor.id,
                action="DOCUMENT_VERSION_BLOCKS_APPROVED",
                target_type="document_version",
                target_id=version.id,
                correlation_id=correlation_id,
                metadata=AuditMetadata(version_number=version.version_number),
            )
            if approved_count > 0 and version.processing_status == "SUCCESS":
                record_version_published(session, version, document.school_id, now)
            session.flush()
            dto = version_dto(version, get_serving_version(session, document_id))
            dto.tutor_coverage = TutorCoverageDTO.model_validate(canonical_tutor_coverage(artifact))
    except Exception as exc:
        if written_canonical_key is not None and (
            not isinstance(exc, DBAPIError) or not exc.connection_invalidated
        ):
            with suppress(OSError):
                storage.delete(written_canonical_key)
        raise
    return dto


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


def _is_reader_noise_block(block: dict, block_type: str | None) -> bool:
    """Filter page chrome, pure visuals, and short unverified OCR dust from Reader."""
    if block_type in SKIPPED_BLOCK_TYPES or block_type in {"Picture", "PictureGroup", "Diagram", "Chart"}:
        return True
    raw = (block.get("text") or "").strip()
    if block_type in {"Table", "Equation", "Formula"}:
        return False
    if (
        block.get("held")
        and block.get("review_approved") is not True
        and len(raw) <= 5
        and not re.search(r"[$\\]", raw)
    ):
        return True
    if block.get("source") == "tesseract_ocr" and block_type == "Text":
        if len(raw) == 1 and not raw.isalnum():
            return True
        if (
            len(raw) <= 2
            and not any(ch.isdigit() for ch in raw)
            and block.get("confidence") is not None
            and float(block["confidence"]) < 0.75
        ):
            return True
    return False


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
            block_type = block.get("type") or block.get("block_type")
            if _is_reader_noise_block(block, block_type):
                continue
            text = raw_block_readable_text(block)
            if (
                block_type in {"Equation", "Formula"}
                and text
                and not text.startswith(("$$", "\\[", "\\begin{"))
                and (block.get("latex") or block.get("source") == "paddleocr_vl_gguf")
            ):
                text = f"$$\n{text}\n$$"
            if text:
                paragraphs.append(text)
                if block_type in {"Heading", "SectionHeader", "Title"}:
                    heading_label = (block.get("text") or text).strip()
                    outline.append(
                        {
                            "id": block.get("block_id") or f"{page_number}-{len(outline) + 1}",
                            "label": heading_label,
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
