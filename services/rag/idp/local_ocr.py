"""Lightweight local CPU OCR fallback for scanned PDFs using RapidOCR (ONNX).

Provides offline/resilient ingestion for image-only scanned PDFs (e.g. Vietnamese
textbooks shared as scanned PDFs) when no external VLM/OCR server is reachable.
Outputs a valid IDP bundle (``canonical.json``, ``pages/p*.md``, ``manifest.json``,
``ingestion_report.json``) compatible with ``DocumentArtifactStore`` and
``canonical_to_rag_chunks``.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import fitz
import numpy as np
from PIL import Image

LOCAL_OCR_VERSION = "idp-local-rapidocr-1"
_VISUAL_CAPTION_RE = re.compile(
    r"\b(?:hình|hinh|bảng|bang|biểu đồ|bieu do|sơ đồ|so do|lược đồ|luoc do|figure|table|chart)\s*\d*",
    re.IGNORECASE,
)
_OCR_ENGINES: dict[str, object] = {}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _get_engine(language: str):
    lang_key = "vi" if (language or "vie").lower().startswith("vi") else "en"
    engine = _OCR_ENGINES.get(lang_key)
    if engine is None:
        from rapidocr import RapidOCR

        engine = RapidOCR(params={"Rec.lang_type": lang_key})
        _OCR_ENGINES[lang_key] = engine
    return engine


def _box_is_diagonal(box, *, slope_threshold: float = 0.27) -> bool:
    """Return True when a quadrilateral OCR box is tilted > ~15 degrees (typical diagonal watermark)."""
    try:
        x0, y0 = float(box[0][0]), float(box[0][1])
        x1, y1 = float(box[1][0]), float(box[1][1])
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        return dx >= 12.0 and (dy / dx) > slope_threshold
    except (TypeError, ValueError, IndexError):
        return False


def _suppress_light_watermark(arr: np.ndarray, *, luma_threshold: float = 180.0) -> np.ndarray:
    """Lift light-gray/translucent full-page watermarks to white while preserving dark ink."""
    gray = np.mean(arr, axis=2)
    cleaned = arr.copy()
    cleaned[gray > luma_threshold] = 255
    return cleaned


def _ordered_lines(res, *, drop_diagonal: bool = True) -> tuple[list[str], int]:
    if res is None or not getattr(res, "txts", None):
        return [], 0
    boxes = getattr(res, "boxes", None)
    txts = list(res.txts)
    if boxes is None or len(boxes) != len(txts):
        return [str(t).strip() for t in txts if str(t).strip()], 0
    items = []
    diagonal_count = 0
    for box, txt in zip(boxes, txts):
        s = str(txt).strip()
        if not s:
            continue
        if drop_diagonal and _box_is_diagonal(box):
            diagonal_count += 1
            continue
        # Top-left (y, x) bucketed by ~12px rows for clean reading order.
        y = float(box[0][1])
        x = float(box[0][0])
        items.append((round(y / 12.0), x, s))
    items.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in items], diagonal_count


def _mean_confidence(res) -> float | None:
    scores = getattr(res, "scores", None)
    if not scores:
        return None
    vals = [float(s) for s in scores if isinstance(s, (int, float))]
    return round(sum(vals) / len(vals), 4) if vals else None


def _vlm_transcribe_hard_page(img_path: Path, page_num: int, language: str, vlm_generator) -> str | None:
    """Escalate a blurry or handwritten page to VLM OCR when a generator is supplied."""
    from .vlm_enricher import _PAGE_OCR_SCHEMA, encode_image_for_vlm

    lang_hint = "tiếng Việt" if (language or "vie").lower().startswith("vi") else language
    data_url = encode_image_for_vlm(img_path, max_side=1280)
    messages = [
        {"role": "system", "content": (
            "You are an accurate educational OCR engine handling blurry or handwritten pages. "
            "Transcribe only legible content faithfully into clean Markdown/LaTeX. "
            "Do not invent unreadable text. Return valid JSON only. /no_think"
        )},
        {"role": "user", "content": [
            {"type": "text", "text": f"Chuyển ảnh trang {page_num} sang Markdown chuẩn ({lang_hint})."},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]},
    ]
    raw = vlm_generator.generate(messages, _PAGE_OCR_SCHEMA)
    if not isinstance(raw, dict) or raw.get("finish_reason") != "stop":
        return None
    parsed = json.loads(raw["text"])
    md = (parsed.get("markdown") or "").strip()
    return md or None


def ingest_scanned_pdf_local_ocr(
    pdf_path: str | Path,
    out_dir: str | Path,
    *,
    language: str = "vie",
    max_pages: int = 20,
    dpi: int = 180,
    page_indices: list[int] | None = None,
    ocr_engine=None,
    vlm_generator=None,
    enable_preprocess: bool = True,
    min_auto_publish_confidence: float = 0.65,
    vlm_escalate_confidence: float = 0.75,
) -> dict:
    """Run local CPU RapidOCR on a scanned PDF with preprocessing, watermark suppression,
    optional VLM escalation for blurry/handwritten pages, and fail-closed review gating.
    """
    src = Path(pdf_path).resolve()
    out = Path(out_dir).resolve()
    pages_dir = out / "pages"
    assets_dir = out / "assets"
    prep_dir = out / "work" / "preprocessed"
    pages_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    engine = ocr_engine or _get_engine(language)
    source_sha256 = _sha256_file(src)
    canonical_pages = []
    auto_publish_blocked = False

    analyze_fn = preprocess_fn = None
    if enable_preprocess:
        try:
            from .documents.preprocess import analyze_page, preprocess_image
            analyze_fn, preprocess_fn = analyze_page, preprocess_image
        except Exception:
            analyze_fn = preprocess_fn = None

    with fitz.open(src) as doc:
        if page_indices is not None:
            selected = [i for i in page_indices if 0 <= i < len(doc)][:max_pages]
        else:
            selected = list(range(min(len(doc), max_pages)))

        for page_index in selected:
            page_num = page_index + 1
            page = doc.load_page(page_index)
            pix = page.get_pixmap(dpi=dpi)
            img_rel = f"assets/page_{page_num:04d}.png"
            img_path = out / img_rel
            pix.save(str(img_path))

            analysis = analyze_fn(img_path) if analyze_fn is not None else {}
            ocr_input_path = img_path
            if (
                preprocess_fn is not None
                and isinstance(analysis, dict)
                and not analysis.get("error")
                and (
                    (analysis.get("needs_deskew") and analysis.get("deskew_supported"))
                    or analysis.get("low_contrast")
                )
            ):
                prep_dir.mkdir(parents=True, exist_ok=True)
                prep_path = prep_dir / f"page_{page_num:04d}.png"
                try:
                    preprocess_fn(img_path, prep_path, analysis)
                    if prep_path.is_file():
                        ocr_input_path = prep_path
                except Exception:
                    ocr_input_path = img_path

            with Image.open(ocr_input_path) as pil_img:
                arr = np.array(pil_img.convert("RGB"))
            res = engine(arr)
            lines, diag_dropped = _ordered_lines(res, drop_diagonal=True)
            mean_conf = _mean_confidence(res)
            watermark_suppressed = False
            # Adaptive full-page watermark pass: if >= 2 tilted diagonal watermark boxes were
            # detected, re-run OCR after lifting light-gray watermark pixels to white so ink
            # crossed by the watermark is recovered cleanly.
            if diag_dropped >= 2:
                cleaned_arr = _suppress_light_watermark(arr)
                res_clean = engine(cleaned_arr)
                clean_lines, _ = _ordered_lines(res_clean, drop_diagonal=True)
                if clean_lines:
                    lines = clean_lines
                    mean_conf = _mean_confidence(res_clean) or mean_conf
                    watermark_suppressed = True
            text = "\n".join(lines).strip()

            review_flags: list[dict] = []
            if watermark_suppressed:
                review_flags.append({
                    "code": "FULL_PAGE_WATERMARK_SUPPRESSED",
                    "severity": "info",
                    "diagonal_boxes": diag_dropped,
                })
            is_blurry = bool(analysis.get("blurry"))
            if is_blurry:
                review_flags.append({
                    "code": "PAGE_BLURRY",
                    "severity": "warning",
                    "laplacian_variance": analysis.get("laplacian_variance"),
                })
            if analysis.get("low_contrast"):
                review_flags.append({
                    "code": "PAGE_LOW_CONTRAST",
                    "severity": "warning",
                    "contrast_std": analysis.get("contrast_std"),
                })
            if analysis.get("skew_estimate_saturated"):
                review_flags.append({
                    "code": "PAGE_NEEDS_DESKEW",
                    "severity": "warning",
                    "skew_angle": analysis.get("skew_angle"),
                })

            vlm_rescued = False
            needs_escalation = (
                is_blurry
                or not text
                or (mean_conf is not None and mean_conf < vlm_escalate_confidence)
            )
            if needs_escalation and vlm_generator is not None:
                try:
                    vlm_md = _vlm_transcribe_hard_page(ocr_input_path, page_num, language, vlm_generator)
                    if vlm_md:
                        text = vlm_md
                        vlm_rescued = True
                        review_flags.append({
                            "code": "VLM_ESCALATED_HARD_PAGE",
                            "severity": "info",
                            "ocr_mean_confidence": mean_conf,
                        })
                except Exception as exc:
                    review_flags.append({
                        "code": "VLM_ESCALATION_FAILED",
                        "severity": "warning",
                        "reason": str(exc)[:160],
                    })

            low_conf = mean_conf is not None and mean_conf < min_auto_publish_confidence
            if not vlm_rescued and (low_conf or is_blurry or not text):
                auto_publish_blocked = True
                if low_conf or not text:
                    review_flags.append({
                        "code": "LOW_OCR_CONFIDENCE",
                        "severity": "warning",
                        "mean_confidence": mean_conf,
                    })

            first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            sec_title = first_line[:120] if first_line else f"Trang {page_num}"

            (pages_dir / f"p{page_num:04d}.md").write_text(text or f"[Trang {page_num}]", encoding="utf-8")
            blocks = [{
                "block_id": f"p{page_num:04d}_b001",
                "order": 1,
                "type": "Text",
                "bbox": [0, 0, pix.width, pix.height],
                "excluded": False,
                "text": text,
                "markdown": text,
                "confidence": mean_conf,
                "section_path": [src.stem, f"Trang {page_num}", sec_title],
                "source": LOCAL_OCR_VERSION,
                "review_flags": review_flags,
            }]
            if _VISUAL_CAPTION_RE.search(text):
                blocks.append({
                    "block_id": f"p{page_num:04d}_fig001",
                    "order": 2,
                    "type": "Picture",
                    "bbox": [0, 0, pix.width, pix.height],
                    "excluded": False,
                    "text": "",
                    "markdown": f"![]({img_rel})",
                    "caption": f"Hình minh họa trang {page_num}",
                    "figure_kind": "informative",
                    "section_path": [src.stem, f"Trang {page_num}", sec_title],
                    "asset_paths": [img_rel],
                    "block_crop_path": img_rel,
                    "source": LOCAL_OCR_VERSION,
                    "review_flags": [],
                })
            canonical_pages.append({
                "page_id": f"p{page_num:04d}",
                "page_number": page_num,
                "page_size": [pix.width, pix.height],
                "status": "ok",
                "preprocessing": analysis or None,
                "source_image_sha256": _sha256_file(img_path),
                "blocks": blocks,
            })

    canonical = {
        "canonical_version": "idp-canonical-1",
        "pipeline_version": LOCAL_OCR_VERSION,
        "source_path": str(src),
        "source_sha256": source_sha256,
        "created_at": _utc_now(),
        "pages": canonical_pages,
    }
    report = {
        "pages": len(canonical_pages),
        "ingestion_pass": True,
        "ingestion_auto_publish_pass": not auto_publish_blocked,
        "ingestion_review_assisted_pass": True,
        "engine": LOCAL_OCR_VERSION,
    }
    manifest = {
        "pipeline_version": LOCAL_OCR_VERSION,
        "source_sha256": source_sha256,
        "pages": len(canonical_pages),
        "created_at": _utc_now(),
    }
    (out / "canonical.json").write_text(json.dumps(canonical, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "ingestion_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"report": report, "ingestion": report, "canonical": canonical}


__all__ = ["LOCAL_OCR_VERSION", "ingest_scanned_pdf_local_ocr"]
