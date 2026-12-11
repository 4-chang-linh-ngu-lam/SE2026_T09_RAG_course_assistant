"""Provider-agnostic VLM adapter for IDP figure description and scanned-PDF OCR fallback.

Uses any OpenAI-compatible vision generator exposing ``generate(messages, schema)``
directly in Python without per-figure shell subprocess overhead.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

VLM_ENRICHER_VERSION = "idp-vlm-enricher-1"
DEFAULT_VLM_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"

_FIGURE_TYPES = {"Picture", "Diagram", "Chart"}

_FIGURE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["figure_kind", "label", "description", "key_facts"],
    "properties": {
        "figure_kind": {"type": "string", "enum": ["informative", "decorative"]},
        "label": {"type": "string", "maxLength": 120},
        "description": {"type": "string", "maxLength": 1200},
        "key_facts": {
            "type": "array",
            "maxItems": 6,
            "items": {"type": "string", "maxLength": 200},
        },
    },
}

_PAGE_OCR_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["section_title", "markdown", "has_visual_figure", "figure_summary"],
    "properties": {
        "section_title": {"type": "string", "maxLength": 200},
        "markdown": {"type": "string", "maxLength": 12000},
        "has_visual_figure": {"type": "boolean"},
        "figure_summary": {"type": "string", "maxLength": 800},
    },
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def encode_image_for_vlm(path: str | Path, *, max_side: int = 1024) -> str:
    """Load an image safely, downscale to <= max_side, and return a PNG data URL."""
    img_path = Path(path)
    if img_path.is_symlink() or not img_path.is_file():
        raise ValueError(f"invalid image path: {img_path}")
    with Image.open(img_path) as img:
        rgb = img.convert("RGB")
        if max(rgb.width, rgb.height) > max_side:
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def describe_figure_vlm(
    image_path: str | Path,
    *,
    generator,
    kind: str = "Picture",
    caption: str = "",
    page_number: int | None = None,
    language: str = "vie",
) -> dict:
    """Describe one cropped figure/diagram/chart with a Vision-Language Model."""
    data_url = encode_image_for_vlm(image_path, max_side=1024)
    lang_hint = "tiếng Việt" if language.startswith("vi") else language
    prompt_text = (
        f"Bạn là hệ thống IDP giáo dục. Hãy phân tích hình ảnh loại '{kind}' "
        f"(trang {page_number or '?'}, chú thích gốc: '{caption or 'không có'}'). "
        f"Trả về JSON theo schema bằng {lang_hint}:\n"
        "- figure_kind: 'decorative' nếu chỉ là logo, viền trang, biểu tượng trang trí không chứa kiến thức; "
        "'informative' nếu là đồ thị, sơ đồ, hình vẽ minh họa bài học, bảng số liệu hoặc công thức.\n"
        "- label: nhãn hình ngắn gọn (vd: 'Hình 3.2' hoặc tên chủ đề hình).\n"
        "- description: mô tả chính xác nội dung trực quan (trục tọa độ, xu hướng đường biểu diễn, màu sắc/mũi tên, các bộ phận, số liệu đọc được). Không bịa thêm kiến thức ngoài hình.\n"
        "- key_facts: tối đa 6 ý chính ngắn gọn đọc được từ hình."
    )
    messages = [
        {"role": "system", "content": "Extract faithful, grounded visual descriptions for educational RAG indexing. Return valid JSON only. /no_think"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        },
    ]
    raw = generator.generate(messages, _FIGURE_SCHEMA)
    if not isinstance(raw, dict) or raw.get("finish_reason") != "stop":
        raise ValueError("vlm_figure_generation_incomplete")
    parsed = json.loads(raw["text"])
    if parsed.get("figure_kind") not in {"informative", "decorative"}:
        raise ValueError("vlm_figure_invalid_kind")
    return parsed


def enrich_canonical_figures_vlm(
    canonical: dict,
    *,
    base_dir: str | Path,
    generator,
    fallback_generator=None,
    language: str = "vie",
    max_figures: int = 12,
) -> tuple[dict, dict]:
    """Enrich Picture/Diagram/Chart blocks in ``canonical`` using a VLM generator.

    Retries on ``fallback_generator`` if provided; otherwise marks failed blocks
    with ``needs_vlm_retry=True`` so background jobs can recover them later.
    """
    updated = copy.deepcopy(canonical)
    root = Path(base_dir).resolve()
    stats = {
        "processed": 0,
        "informative": 0,
        "decorative": 0,
        "failed": 0,
        "skipped": 0,
        "fallback_used": 0,
    }

    for page in updated.get("pages") or ():
        page_num = int(page.get("page_number") or 1)
        for block in page.get("blocks") or ():
            if stats["processed"] >= max_figures:
                stats["skipped"] += 1
                continue
            btype = block.get("type") or block.get("block_type")
            if btype not in _FIGURE_TYPES:
                continue
            if block.get("description") or block.get("excluded") or block.get("figure_kind") == "decorative":
                stats["skipped"] += 1
                continue
            raw_paths = []
            if block.get("block_crop_path"):
                raw_paths.append(block["block_crop_path"])
            raw_paths.extend(block.get("asset_paths") or ())
            img_path = None
            for raw_p in raw_paths:
                cand = Path(raw_p)
                if not cand.is_absolute():
                    cand = (root / cand).resolve()
                if cand.is_file() and not cand.is_symlink():
                    img_path = cand
                    break
            if img_path is None:
                stats["skipped"] += 1
                continue
            try:
                try:
                    info = describe_figure_vlm(
                        img_path,
                        generator=generator,
                        kind=btype,
                        caption=str(block.get("caption") or block.get("text") or ""),
                        page_number=page_num,
                        language=language,
                    )
                except Exception:
                    if fallback_generator is None:
                        raise
                    info = describe_figure_vlm(
                        img_path,
                        generator=fallback_generator,
                        kind=btype,
                        caption=str(block.get("caption") or block.get("text") or ""),
                        page_number=page_num,
                        language=language,
                    )
                    stats["fallback_used"] += 1
                stats["processed"] += 1
                block.pop("needs_vlm_retry", None)
                block["figure_kind"] = info["figure_kind"]
                if info["figure_kind"] == "decorative":
                    stats["decorative"] += 1
                else:
                    stats["informative"] += 1
                    block["description"] = info["description"].strip()
                    if not (block.get("caption") or "").strip() and info.get("label"):
                        block["caption"] = info["label"].strip()
                    if info.get("key_facts"):
                        block["visual_facts"] = {
                            f"fact_{i}": fact for i, fact in enumerate(info["key_facts"], 1) if fact
                        }
                block["figure_description_provenance"] = {
                    "producer": VLM_ENRICHER_VERSION,
                    "crop_sha256": _sha256_file(img_path),
                    "described_at": _utc_now(),
                }
            except Exception as exc:
                stats["failed"] += 1
                block["needs_vlm_retry"] = True
                block.setdefault("review_flags", []).append({
                    "code": "VLM_FIGURE_DESCRIPTION_FAILED",
                    "severity": "warning",
                    "reason": str(exc)[:200],
                })
    return updated, stats


def ingest_scanned_pdf_vlm(
    pdf_path: str | Path,
    out_dir: str | Path,
    *,
    generator,
    language: str = "vie",
    max_pages: int = 20,
    dpi: int = 150,
) -> dict:
    """Fallback VLM OCR for scanned PDFs with no usable text layer.

    Renders pages via PyMuPDF (``fitz``), transcribes text + Markdown tables +
    LaTeX formulas + figure summaries via NIM VLM, and writes a complete
    ``canonical.json`` + ``pages/p*.md`` + ``manifest.json`` + ``ingestion_report.json``
    bundle compatible with ``DocumentArtifactStore.upload_canonical``.
    """
    import fitz  # PyMuPDF

    src = Path(pdf_path).resolve()
    out = Path(out_dir).resolve()
    pages_dir = out / "pages"
    assets_dir = out / "assets"
    pages_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    source_sha256 = _sha256_file(src)
    canonical_pages = []
    lang_hint = "tiếng Việt" if language.startswith("vi") else language

    with fitz.open(src) as doc:
        total_pages = min(len(doc), max_pages)
        for page_index in range(total_pages):
            page_num = page_index + 1
            page = doc.load_page(page_index)
            pix = page.get_pixmap(dpi=dpi)
            img_rel = f"assets/page_{page_num:04d}.png"
            img_path = out / img_rel
            pix.save(str(img_path))

            data_url = encode_image_for_vlm(img_path, max_side=1280)
            messages = [
                {"role": "system", "content": (
                    "You are an accurate educational document OCR engine. Transcribe the page image "
                    "faithfully into clean Markdown. Preserve tables as Markdown tables and math "
                    "formulas as LaTeX ($...$ or $$...$$). Do not invent content not on the page. "
                    "Return valid JSON only. /no_think"
                )},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": (
                            f"Hãy chuyển ảnh trang {page_num} sang Markdown chuẩn ({lang_hint}). "
                            "Giữ nguyên tiêu đề mục, bảng Markdown và công thức LaTeX. "
                            "Nếu trang có hình vẽ/đồ thị/biểu đồ quan trọng, đặt has_visual_figure=true và mô tả ngắn trong figure_summary."
                        )},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ]
            raw = generator.generate(messages, _PAGE_OCR_SCHEMA)
            if not isinstance(raw, dict) or raw.get("finish_reason") != "stop":
                raise ValueError(f"vlm_page_ocr_incomplete_page_{page_num}")
            parsed = json.loads(raw["text"])
            md = parsed["markdown"].strip()
            sec_title = (parsed.get("section_title") or f"Trang {page_num}").strip()

            (pages_dir / f"p{page_num:04d}.md").write_text(md, encoding="utf-8")
            blocks = [{
                "block_id": f"p{page_num:04d}_b001",
                "order": 1,
                "type": "Text",
                "bbox": [0, 0, pix.width, pix.height],
                "excluded": False,
                "text": md,
                "markdown": md,
                "section_path": [src.stem, sec_title],
                "source": VLM_ENRICHER_VERSION,
                "review_flags": [],
            }]
            if parsed.get("has_visual_figure") and (parsed.get("figure_summary") or "").strip():
                blocks.append({
                    "block_id": f"p{page_num:04d}_fig001",
                    "order": 2,
                    "type": "Picture",
                    "bbox": [0, 0, pix.width, pix.height],
                    "excluded": False,
                    "text": "",
                    "markdown": f"![]({img_rel})",
                    "caption": sec_title,
                    "description": parsed["figure_summary"].strip(),
                    "figure_kind": "informative",
                    "section_path": [src.stem, sec_title],
                    "asset_paths": [img_rel],
                    "block_crop_path": img_rel,
                    "source": VLM_ENRICHER_VERSION,
                    "review_flags": [],
                })
            canonical_pages.append({
                "page_id": f"p{page_num:04d}",
                "page_number": page_num,
                "page_size": [pix.width, pix.height],
                "status": "ok",
                "source_image_sha256": _sha256_file(img_path),
                "blocks": blocks,
            })

    canonical = {
        "canonical_version": "idp-canonical-1",
        "pipeline_version": VLM_ENRICHER_VERSION,
        "source_path": str(src),
        "source_sha256": source_sha256,
        "created_at": _utc_now(),
        "pages": canonical_pages,
    }
    report = {
        "pages": len(canonical_pages),
        "ingestion_pass": True,
        "ingestion_auto_publish_pass": True,
        "ingestion_review_assisted_pass": True,
        "engine": VLM_ENRICHER_VERSION,
    }
    manifest = {
        "pipeline_version": VLM_ENRICHER_VERSION,
        "source_sha256": source_sha256,
        "pages": len(canonical_pages),
        "created_at": _utc_now(),
    }
    (out / "canonical.json").write_text(json.dumps(canonical, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "ingestion_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"report": report, "ingestion": report, "canonical": canonical}


__all__ = [
    "DEFAULT_VLM_MODEL",
    "VLM_ENRICHER_VERSION",
    "describe_figure_vlm",
    "encode_image_for_vlm",
    "enrich_canonical_figures_vlm",
    "ingest_scanned_pdf_vlm",
]
