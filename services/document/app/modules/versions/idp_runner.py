"""Run IDP ingestion and read its Canonical and quality artifacts."""

import json
import re
import sys
import threading
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

from app.common.config import Settings
from app.common.types import DocumentFormat
from app.modules.versions.service import canonical_page_number, project_canonical

SOURCE_SUFFIX: dict[DocumentFormat, str] = {
    "PDF": ".pdf",
    "PPTX": ".pptx",
    "DOCX": ".docx",
    "TXT": ".txt",
    "MARKDOWN": ".md",
}
CANONICAL_SCHEMAS = {"idp-canonical-1", "idp-canonical-2"}
SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
PROCESSING_ERROR_MESSAGE = "Không thể xử lý tài liệu. Vui lòng thử lại."
_AI_OCR_CLIENT_LOCK = threading.Lock()
_AI_OCR_CLIENT = None


@dataclass(frozen=True)
class IdpRunOutcome:
    status: Literal["SUCCESS", "NEEDS_REVIEW", "FAILED"]
    canonical_bytes: bytes | None = None
    canonical_schema_version: str | None = None
    page_count: int | None = None
    review_summary: dict | None = None
    error_code: str | None = None
    error_message: str | None = None


def _ensure_idp_importable(config: Settings) -> None:
    if find_spec("idp") is None:
        root = config.idp_package_path or Path(__file__).resolve().parents[4] / "rag"
        root = root.resolve()
        if not (root / "idp").is_dir():
            raise ImportError("IDP package unavailable")
        sys.path.insert(0, str(root))


def close_external_ocr_client() -> None:
    global _AI_OCR_CLIENT
    with _AI_OCR_CLIENT_LOCK:
        client, _AI_OCR_CLIENT = _AI_OCR_CLIENT, None
    if client is not None:
        from idp.backends.text_ocr import configure_external_ocr

        configure_external_ocr(None, required=False)
        client.close()


def _read_report(path: Path) -> dict:
    if not path.is_file():
        return {}
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise TypeError
    return report


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _flag_code(value: object) -> str | None:
    return value if isinstance(value, str) and SAFE_CODE.fullmatch(value) else None


def _review_summary(canonical: dict, report: dict, ingestion: dict, out_dir: Path) -> dict:
    items = set()
    codes = set()
    pages = set()

    def add_flag(flag: object, page: int | None, block: str | None = None) -> None:
        if isinstance(flag, dict):
            severity = flag.get("severity")
            if severity is not None and severity not in {"warning", "error"}:
                return
            flag = flag.get("code")
        if code := _flag_code(flag):
            items.add((page, block, code))
            codes.add(code)
            if page is not None:
                pages.add(page)

    for page in canonical.get("pages") or []:
        number = canonical_page_number(page)
        for flag in [*(page.get("review_flags") or []), *(page.get("review") or [])]:
            add_flag(flag, number)
        for block in page["blocks"]:
            for flag in block.get("review_flags") or []:
                add_flag(flag, number, block.get("block_id"))

    queue_path = out_dir / "review_queue.jsonl"
    queue = []
    if queue_path.is_file():
        with queue_path.open(encoding="utf-8") as stream:
            queue = [json.loads(line) for line in stream if line.strip()]
    for source in (report, ingestion):
        for field in ("review", "review_items"):
            if isinstance(source.get(field), list):
                queue.extend(source[field])
    for item in queue:
        if isinstance(item, dict):
            page = _positive_int(item.get("page") or item.get("page_id") or item.get("page_number"))
            for flag in item.get("flags") or [item]:
                add_flag(flag, page, item.get("block_id"))

    quality = ingestion.get("quality") or report.get("ingestion_quality") or {}
    codes.update(code for key in quality.get("review_codes", {}) if (code := _flag_code(key)))
    pages.update(
        page for value in quality.get("review_pages", []) if (page := _positive_int(value))
    )
    checks = ingestion.get("checks") or report.get("ingestion_checks") or {}
    for key, check in checks.items():
        passed = check.get("pass") if isinstance(check, dict) else check
        if passed is False:
            add_flag(key.upper(), None)
    return {
        "review_item_count": max(
            len(items),
            _positive_int(report.get("review_items")) or 0,
            _positive_int(quality.get("review_items")) or 0,
        ),
        "flag_codes": sorted(codes),
        "flagged_pages": sorted(pages),
    }


def probe_idp_runtime(config: Settings) -> dict | None:
    """Inspect IDP Python/binary runtime compatibility without aborting CPU worker startup."""
    try:
        _ensure_idp_importable(config)
        from idp.runtime.compatibility import probe_runtime

        return probe_runtime(force_refresh=True)
    except Exception:  # noqa: BLE001 - runtime probe warnings must not fail worker startup.
        return None


def _read_outcome(out_dir: Path, result: dict, file_type: DocumentFormat) -> IdpRunOutcome:
    report = _read_report(out_dir / "report.json")
    ingestion = _read_report(out_dir / "ingestion_report.json") or result.get("ingestion") or {}
    report = {**result, **(result.get("report") or {}), **report}
    auto_publish = report.get("ingestion_auto_publish_pass", ingestion.get("auto_publish_pass"))
    assisted = report.get("ingestion_review_assisted_pass", ingestion.get("review_assisted_pass"))
    if auto_publish is not True and assisted is not True:
        return IdpRunOutcome(
            "FAILED",
            error_code="IDP_QUALITY_FAILED",
            error_message="Tài liệu chưa đạt yêu cầu xử lý. Vui lòng kiểm tra và thử lại.",
        )

    raw = (out_dir / "canonical.json").read_bytes()
    canonical = json.loads(raw.decode("utf-8"))
    if not isinstance(canonical, dict):
        raise TypeError
    schema = canonical.get("schema_version")
    if schema not in CANONICAL_SCHEMAS or not project_canonical(canonical, file_type).pages:
        raise ValueError
    return IdpRunOutcome(
        "SUCCESS" if auto_publish is True else "NEEDS_REVIEW",
        canonical_bytes=raw,
        canonical_schema_version=schema,
        page_count=len(canonical.get("pages") or []) or _positive_int(report.get("pages")),
        review_summary=None
        if auto_publish is True
        else _review_summary(canonical, report, ingestion, out_dir),
    )


def run_idp_for_version(
    source_path: Path, work_out_dir: Path, *, config: Settings, file_type: DocumentFormat
) -> IdpRunOutcome:
    try:
        _ensure_idp_importable(config)
        from idp.input.filetypes import InputError, InputLimits

        try:
            suffixes = {SOURCE_SUFFIX[file_type]}
            if file_type == "MARKDOWN":
                suffixes.add(".markdown")
            if source_path.suffix.lower() not in suffixes:
                raise InputError("UNSUPPORTED_FILE_TYPE", "Unexpected source extension")
            from idp.ingest import ingest_file
            from idp.pipeline.scheduler import GLOBAL_MODEL_POOL

            if config.idp_external_ocr_enabled:
                from idp.backends.text_ocr import OCRProviderUnavailable, configure_external_ocr

                from app.modules.versions.ai_ocr_client import AIServiceOCRClient

                if not config.ai_api_url or config.ai_internal_service_secret is None:
                    configure_external_ocr(None, required=True)
                    raise RuntimeError("External OCR is enabled but the AI service is not configured")
                global _AI_OCR_CLIENT
                with _AI_OCR_CLIENT_LOCK:
                    if _AI_OCR_CLIENT is None:
                        _AI_OCR_CLIENT = AIServiceOCRClient(
                            config.ai_api_url,
                            config.ai_internal_service_secret,
                            tuple(config.idp_ocr_language.split("+")),
                        )
                    ocr_client = _AI_OCR_CLIENT
                configure_external_ocr(ocr_client, required=True)
            else:
                from idp.backends.text_ocr import OCRProviderUnavailable, configure_external_ocr

                # When external OCR API is not enabled, allow local Tesseract OCR fallback
                # installed in the worker image instead of hard-failing scanned PDFs.
                configure_external_ocr(None, required=False)

            allowed_hosts = tuple(config.idp_allowed_model_hosts)
            service_key = (
                config.idp_model_service_key.get_secret_value()
                if config.idp_model_service_key is not None
                else None
            )

            vl_reader = None
            if config.idp_vl_ocr_url:
                vl_reader = GLOBAL_MODEL_POOL.get_vision_backend(
                    config.idp_vl_ocr_url,
                    revision=config.idp_vl_ocr_revision,
                    parallel=config.idp_vl_ocr_parallel,
                    allowed_hosts=allowed_hosts,
                    service_key=service_key,
                )

            dual_reader = None
            if config.idp_dual_read_enabled and config.idp_vl_ocr_url:
                from idp.backends.vision_ocr import PaddleGGUFTextReader

                dual_reader = PaddleGGUFTextReader(
                    config.idp_vl_ocr_url,
                    revision=config.idp_vl_ocr_revision,
                    allowed_hosts=allowed_hosts,
                    service_key=service_key,
                )

            layout_detector = None
            if config.idp_layout_url:
                layout_detector = GLOBAL_MODEL_POOL.get_remote_layout_detector(
                    config.idp_layout_url,
                    layout_policy=config.idp_layout_policy,
                    revision=config.idp_layout_revision,
                    allowed_hosts=allowed_hosts,
                    service_key=service_key,
                )
            elif config.idp_layout_model_dir is not None:
                layout_detector = GLOBAL_MODEL_POOL.get_layout_detector(
                    config.idp_layout_model_dir,
                    layout_policy=config.idp_layout_policy,
                    device=config.idp_layout_device,
                    serving_mode=config.idp_model_serving_mode,
                )

            try:
                result = ingest_file(
                    source_path,
                    work_out_dir,
                    limits=InputLimits(
                        max_bytes=config.document_max_size_bytes,
                        max_pages=config.document_max_pages,
                    ),
                    profile=config.idp_profile,
                    language=config.idp_ocr_language,
                    tables=config.idp_tables,
                    table_engine=config.idp_table_engine,
                    vlm_mode=config.idp_vlm_mode,
                    region_recovery=config.idp_region_recovery,
                    vl_reader=vl_reader,
                    dual_reader=dual_reader,
                    layout_detector=layout_detector,
                    workers=config.idp_cpu_workers,
                    gpu_concurrency=config.idp_vl_ocr_parallel,
                    page_batch_size=config.idp_page_batch_size,
                    serving_mode=config.idp_model_serving_mode,
                    allowed_model_hosts=allowed_hosts,
                    model_service_key=service_key,
                )
            except OCRProviderUnavailable:
                return IdpRunOutcome(
                    "FAILED",
                    error_code="OCR_UNAVAILABLE",
                    error_message="Dịch vụ OCR API chưa sẵn sàng cho tài liệu scan.",
                )
            return _read_outcome(work_out_dir, result, file_type)
        except InputError as exc:
            return IdpRunOutcome(
                "FAILED",
                error_code=_flag_code(exc.code) or "IDP_PROCESSING_ERROR",
                error_message="Không thể đọc tài liệu. Vui lòng kiểm tra tệp và thử lại.",
            )
    except ImportError:
        return IdpRunOutcome(
            "FAILED", error_code="IDP_UNAVAILABLE", error_message=PROCESSING_ERROR_MESSAGE
        )
    except Exception:  # noqa: BLE001 - IDP parser and artifact failures stay within the job.
        return IdpRunOutcome(
            "FAILED", error_code="IDP_PROCESSING_ERROR", error_message=PROCESSING_ERROR_MESSAGE
        )
