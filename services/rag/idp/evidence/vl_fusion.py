"""Selective VLM token-logprob fusion, diacritic repair, and LaTeX validation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path
import re

from PIL import Image

from idp.backends.vision_ocr import SOURCE, VL_PRIMARY_VERSION, _unwrap_latex
from idp.evidence.cross_read import (
    LOW,
    line_confidence,
    numeric_disagreements,
    repair_line,
    split_lines,
    word_probs,
)
from idp.processing.figure import is_structural_section_header, section_level
from idp.processing.formula import normalize_latex, validate_latex
from idp.processing.reading_order import order_page_blocks
from idp.validation.calibration import build_confidence_meta

REPLACED_TYPES = {"Text", "Equation", "ListGroup", "SectionHeader"}
MAX_CROP_PIXELS = 1_500_000
PAD = 10
GROUP_LINES = 7


def _intersect(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _area(box) -> float:
    return max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _vertical_iou(a, b) -> float:
    inter = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    union = max(1e-6, max(a[3], b[3]) - min(a[1], b[1]))
    return inter / union


def _region_blocks(page: dict, box) -> list[dict]:
    return [
        b
        for b in page.get("blocks") or []
        if b.get("block_type") in {"Text", "Equation", "SectionHeader", "ListGroup"}
        and b.get("bbox")
        and (
            _intersect(b["bbox"], box) / _area(b["bbox"]) > 0.5
            or _intersect(b["bbox"], box) / _area(box) > 0.5
        )
    ]


def _region_tess(page: dict, box) -> str:
    return "\n".join(b.get("text") or "" for b in _region_blocks(page, box))


def _region_words(page: dict, box) -> list | None:
    """Tesseract words with confidences for the region, or None if any line lacks them."""
    words: list = []
    for block in _region_blocks(page, box):
        if not isinstance(block.get("ocr_words"), list) or not block["ocr_words"]:
            return None
        words.extend(block["ocr_words"])
    return words or None


def regions(page: dict) -> list[tuple[str, tuple, list]]:
    """Group Tesseract text lines (up to GROUP_LINES) plus structured formula regions."""
    size = page.get("page_size") or [0, 0]
    enrichment = page.get("structured_enrichment") or {}
    image_size = enrichment.get("image_size") or size
    sx = size[0] / image_size[0] if image_size and image_size[0] else 1.0
    sy = size[1] / image_size[1] if image_size and image_size[1] else 1.0
    structure = []
    for region in enrichment.get("regions") or []:
        box = region.get("pixel_bbox")
        if region.get("kind") in ("Equation", "Table") and box:
            structure.append((region["kind"], (box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), []))
    grouped = []
    for block in page.get("blocks") or []:
        if block.get("block_type") != "Text" or block.get("excluded_from_content") or not block.get("bbox"):
            continue
        box = tuple(block["bbox"])
        if any(_intersect(box, other) / _area(box) > 0.55 for _, other, _ in structure):
            continue
        if grouped:
            current, lines = grouped[-1]
            overlap = max(0, min(current[2], box[2]) - max(current[0], box[0]))
            if (
                len(lines) < GROUP_LINES
                and -15 <= box[1] - current[3] <= 65
                and abs(current[0] - box[0]) < 170
                and overlap >= 0.65 * min(current[2] - current[0], box[2] - box[0])
            ):
                grouped[-1] = (
                    (min(current[0], box[0]), min(current[1], box[1]), max(current[2], box[2]), max(current[3], box[3])),
                    lines + [box],
                )
                continue
        grouped.append((box, [box]))
    texts = [("Text", box, lines) for box, lines in grouped]
    formulas = [r for r in structure if r[0] == "Equation"]
    return sorted(texts + formulas, key=lambda r: (r[1][1], r[1][0]))


DUPLICATE_MIN_CHARS = 8


def _read_key(text: str | None) -> str:
    key = re.sub(r"\s+|\$|\\[()\[\]]", "", text or "").casefold()
    return re.sub(r"(?<=\d)\.(?=\d)", ",", key)  # "19.5" and "19,5" are the same read


def _exclude_duplicate_reads(blocks: list[dict]) -> int:
    """Overlapping VLM tasks (a merged multi-line region and its own lines) read the
    same pixels twice. Keep the tighter box, exclude the other from content (lossless).
    """
    excluded = 0
    for i, a in enumerate(blocks):
        if a.get("excluded_from_content"):
            continue
        key = _read_key(a.get("text"))
        if len(key) < DUPLICATE_MIN_CHARS:
            continue
        for b in blocks[i + 1:]:
            if b.get("excluded_from_content") or _read_key(b.get("text")) != key:
                continue
            if _intersect(a["bbox"], b["bbox"]) / min(_area(a["bbox"]), _area(b["bbox"])) < 0.5:
                continue
            keep, drop = sorted(
                (a, b), key=lambda x: (_area(x["bbox"]), -(x.get("confidence") or 0.0))
            )
            drop["excluded_from_content"] = True
            drop["review_flags"].append({
                "block_id": drop["block_id"],
                "code": "OCR_VL_DUPLICATE_READ",
                "severity": "info",
                "duplicate_of": keep["block_id"],
            })
            excluded += 1
            if drop is a:
                break
    return excluded


def _normalize_vl_read(raw, kind: str) -> tuple[list[list[tuple]] | None, bool]:
    """Normalize token tuples, dict ({tokens|text|latex}), or str into lines and scored flag."""
    if raw is None:
        return None, True
    if isinstance(raw, dict):
        if isinstance(raw.get("tokens"), list):
            raw = raw["tokens"]
        else:
            text = (
                raw.get("latex" if kind == "Equation" else "text")
                or raw.get("text")
                or raw.get("latex")
            )
            if not isinstance(text, str) or not text.strip():
                return None, False
            lines = [[(line.strip(), None, [])] for line in text.splitlines() if line.strip()]
            return (lines or None), False
    if isinstance(raw, str):
        if not raw.strip():
            return None, False
        lines = [[(line.strip(), None, [])] for line in raw.splitlines() if line.strip()]
        return (lines or None), False
    if isinstance(raw, (list, tuple)):
        if not raw:
            return None, True
        return split_lines(raw), True
    return None, True


def fuse_vl_regions(
    page: dict,
    page_regions: list[tuple[str, tuple, list]],
    reads: list[tuple[list | dict | str | None, Exception | None]],
    *,
    replace_all_text: bool = False,
    reader_identity: dict | None = None,
) -> dict:
    """Fuse VLM region readings into ``page`` in place, keeping unescalated & failed blocks."""
    summary = {
        "version": VL_PRIMARY_VERSION,
        "reader": reader_identity,
        "regions": 0,
        "lines": 0,
        "low_confidence": 0,
        "repairs": 0,
        "failed": 0,
    }
    size = page.get("page_size") or [0, 0]
    if not size[0] or not size[1]:
        return summary
    tables = [b for b in page.get("blocks") or [] if b.get("block_type") == "Table"]
    new_blocks: list[dict] = []
    failed_regions: list[dict] = []
    succeeded_boxes: list[tuple] = []

    for index, ((kind, box, lines), (tokens, error)) in enumerate(zip(page_regions, reads)):
        summary["regions"] += 1
        out_lines, scored = _normalize_vl_read(tokens, kind) if error is None else (None, True)
        if error is not None or not out_lines:
            summary["failed"] += 1
            failed_regions.append({
                "bbox": list(box),
                "kind": kind,
                "reason": type(error).__name__ if error is not None else "empty_vlm_output",
            })
            continue
        tess_text = _region_tess(page, box)
        tess_words = {w for w, _ in word_probs([(tess_text, 1.0)])}
        region_ocr_words = _region_words(page, box)
        if region_ocr_words:
            repair_tess_words = {
                w
                for word_text, word_conf in region_ocr_words
                if float(word_conf) >= 0.80
                for w, _ in word_probs([(str(word_text), 1.0)])
            }
        else:
            repair_tess_words = tess_words
        boxes = lines if len(lines) == len(out_lines) else [box] * len(out_lines)
        # Whole-region check against the Tesseract text this read replaces: a number the
        # two readers put in the same slot but read differently cannot be published from
        # either reader alone.
        disagree: dict[int, list[dict]] = {}
        if tess_text.strip():
            line_texts = ["".join(t[0] for t in lt) for lt in out_lines]
            for item in numeric_disagreements(line_texts, tess_text, region_ocr_words):
                disagree.setdefault(item["line"], []).append(
                    {"read": item["read"], "ocr": item["ocr"], "ocr_confidence": item["ocr_confidence"]}
                )
        region_blocks: list[dict] = []
        for j, (line_tokens, line_box) in enumerate(zip(out_lines, boxes)):
            conf_kind = "Text" if kind == "SectionHeader" else kind
            if scored:
                line_tokens, repairs = repair_line(line_tokens, repair_tess_words)
                confidence = line_confidence(line_tokens, conf_kind, tess_text, tess_words)
                if confidence is None:
                    continue
                score_kind = "vlm_min_token_prob"
            else:
                repairs = []
                confidence = None
                score_kind = "vlm_unscored"
            text = "".join(t[0] for t in line_tokens).strip()
            if not text:
                continue
            block_id = f"p{page['page_id']:04d}_vl{index:03d}_{j:02d}"
            flags: list[dict] = [{
                "block_id": block_id,
                "code": "OCR_VL_PRIMARY",
                "severity": "info",
                "version": VL_PRIMARY_VERSION,
            }]
            if repairs:
                flags.append({
                    "block_id": block_id,
                    "code": "OCR_VL_MARKS_REPAIRED",
                    "severity": "info",
                    "repairs": repairs,
                })
                summary["repairs"] += len(repairs)
            if j in disagree:
                flags.append({
                    "block_id": block_id,
                    "code": "OCR_DUAL_READ_DISAGREE",
                    "severity": "warning",
                    "version": VL_PRIMARY_VERSION,
                    "alternative": tess_text[:1000],
                    "numbers": disagree[j],
                })
                summary["numeric_disagreements"] = summary.get("numeric_disagreements", 0) + 1
            if confidence is not None and confidence < LOW:
                flags.append({"block_id": block_id, "code": "LOW_CONFIDENCE", "severity": "warning"})
                summary["low_confidence"] += 1
            elif confidence is None:
                flags.append({"block_id": block_id, "code": "VLM_UNSCORED_REVIEW", "severity": "warning"})
            bx0, by0, bx1, by1 = line_box
            latex_list: list[str] = []
            latex_vals: list[dict] = []
            block_type = (
                "Equation"
                if kind == "Equation"
                else ("SectionHeader" if kind == "SectionHeader" and is_structural_section_header(text) else "Text")
            )
            markdown = text
            if kind == "Equation":
                tex = normalize_latex(_unwrap_latex(text))
                if not tex:
                    continue
                val = validate_latex(tex).as_dict()
                latex_list = [tex]
                latex_vals = [val]
                text = tex
                markdown = f"$$\n{tex}\n$$"
                if not val["valid"]:
                    flags.append({"block_id": block_id, "code": "LATEX_INVALID", "severity": "warning"})
            elif block_type == "SectionHeader" and len(text) <= 240:
                markdown = f"{'#' * min(6, section_level(text))} {text}"
            conf_meta = build_confidence_meta(
                confidence,
                source=SOURCE,
                score_kind=score_kind,
            )
            block_entry = {
                "block_id": block_id,
                "block_type": block_type,
                "bbox": [max(0, bx0), max(0, by0), min(size[0], bx1), min(size[1], by1)],
                "text": text,
                "markdown": markdown,
                "latex": latex_list,
                "latex_validation": latex_vals,
                "source": SOURCE,
                "confidence": confidence,
                "confidence_meta": conf_meta,
                "review_flags": flags,
                "excluded_from_content": False,
                "asset_paths": [],
                "section_path": [],
                "page": page.get("page_id"),
            }
            region_blocks.append(block_entry)
        if region_blocks:
            new_blocks.extend(region_blocks)
            succeeded_boxes.append(box)
        else:
            summary["failed"] += 1
            failed_regions.append({"bbox": list(box), "kind": kind, "reason": "no_confirmed_tokens"})

    summary["duplicates"] = _exclude_duplicate_reads(new_blocks)

    if not new_blocks:
        summary["failed_regions"] = failed_regions
        page["vl_primary"] = summary
        return summary

    active_new = [
        (nb, [w for w, _ in word_probs([(nb.get("text") or "", 1.0)])])
        for nb in new_blocks
        if not nb.get("excluded_from_content") and nb.get("bbox")
    ]
    failed_boxes = [r["bbox"] for r in failed_regions]
    keep = []
    for block in page.get("blocks") or []:
        box = block.get("bbox")
        in_table = box and any(_intersect(box, t["bbox"]) / _area(box) > 0.55 for t in tables)
        in_failed = box and any(_intersect(box, f) / _area(box) > 0.5 for f in failed_boxes)
        btype = block.get("block_type")
        if replace_all_text:
            if btype not in REPLACED_TYPES or in_table or in_failed:
                keep.append(block)
        else:
            covered_by_succeeded = bool(
                box
                and any(
                    _intersect(box, sb) / _area(box) > 0.55
                    or (_intersect(box, sb) / _area(sb) > 0.75 and _vertical_iou(box, sb) > 0.65)
                    for sb in succeeded_boxes
                )
            )
            if (
                not covered_by_succeeded
                and box
                and btype in REPLACED_TYPES
                and not in_table
                and (block.get("source") or "").startswith("tesseract")
                and (box[2] - box[0]) >= 0.65 * size[0]
            ):
                tess_words_list = [w for w, _ in word_probs([(block.get("text") or "", 1.0)])]
                if len(tess_words_list) >= 5:
                    combined_nb_words: set[str] = set()
                    has_prefix_match = False
                    for nb, nb_words in active_new:
                        nbox = nb["bbox"]
                        y_ov = min(box[3], nbox[3]) - max(box[1], nbox[1])
                        min_h = max(1.0, min(box[3] - box[1], nbox[3] - nbox[1]))
                        if y_ov / min_h >= 0.45:
                            combined_nb_words.update(nb_words)
                            if len(nb_words) >= 5 and tess_words_list[:5] == nb_words[:5]:
                                has_prefix_match = True
                    overlap_hits = sum(1 for w in tess_words_list if w in combined_nb_words)
                    if has_prefix_match or (
                        overlap_hits >= 5 and overlap_hits / len(tess_words_list) >= 0.45
                    ):
                        covered_by_succeeded = True
            if btype not in REPLACED_TYPES or in_table or in_failed or not covered_by_succeeded:
                keep.append(block)

    page["blocks"] = order_page_blocks(keep + new_blocks, float(size[0]))
    enrichment = page.get("structured_enrichment")
    if enrichment:
        size = page.get("page_size") or [0, 0]
        image_size = enrichment.get("image_size") or size
        sx = size[0] / image_size[0] if image_size and image_size[0] else 1.0
        sy = size[1] / image_size[1] if image_size and image_size[1] else 1.0

        def _region_box(reg: dict):
            box = reg.get("bbox")
            if box:
                return tuple(box)
            pbox = reg.get("pixel_bbox")
            if pbox:
                return (pbox[0] * sx, pbox[1] * sy, pbox[2] * sx, pbox[3] * sy)
            return None

        remaining_regions = []
        for reg in enrichment.get("regions") or []:
            if reg.get("kind") == "Equation":
                rbox = _region_box(reg)
                if rbox and any(_intersect(rbox, sb) / _area(rbox) > 0.55 for sb in succeeded_boxes):
                    continue
            remaining_regions.append(reg)
        enrichment["regions"] = remaining_regions
    kept_ids = {b.get("block_id") for b in page["blocks"] if b.get("block_id") is not None}
    has_unresolved_regions = bool(
        enrichment
        and any(
            reg.get("status") in {"unresolved", "budget_limit", "pixel_limit"}
            or reg.get("recognition_skipped") == "budget_limit"
            or (reg.get("kind") == "Equation" and reg.get("status") is None)
            for reg in (enrichment.get("regions") or [])
        )
    )
    failed_structured = any(r.get("kind") in {"Equation", "Table"} for r in failed_regions)
    clear_structured_flags = not failed_structured and not has_unresolved_regions
    page["review"] = [
        f for f in page.get("review") or []
        if (f.get("block_id") is not None and f.get("block_id") in kept_ids)
        or (
            f.get("block_id") is None
            and (
                not clear_structured_flags
                or f.get("code") not in {"STRUCTURED_REGION_UNRESOLVED", "STRUCTURED_BUDGET_EXHAUSTED"}
            )
        )
    ]
    summary["lines"] = len(new_blocks)
    summary["failed_regions"] = failed_regions
    page["vl_primary"] = summary
    return summary


def vl_reread_page(
    page: dict,
    image_path: str | Path,
    reader,
    *,
    page_regions: list[tuple[str, tuple, list]] | None = None,
    replace_all_text: bool = True,
    gpu_queue=None,
) -> dict:
    """Read specified (or all) text/formula regions on a page with PaddleOCR-VL."""
    size = page.get("page_size") or [0, 0]
    if not size[0] or not size[1]:
        return {
            "version": VL_PRIMARY_VERSION,
            "reader": getattr(reader, "identity", None),
            "regions": 0, "lines": 0, "low_confidence": 0, "repairs": 0, "failed": 0,
        }
    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
    ix, iy = image.width / size[0], image.height / size[1]
    selected_regions = regions(page) if page_regions is None else page_regions
    crops: list[tuple[Image.Image, str]] = []
    for kind, box, _ in selected_regions:
        x0, y0, x1, y1 = box
        raw_w = max(1.0, (x1 - x0) * ix)
        raw_h = max(1.0, (y1 - y0) * iy)
        pad = max(PAD, min(18, int(round(0.15 * min(raw_w, raw_h))))) if min(raw_w, raw_h) < 40 else PAD
        crop = image.crop((
            max(0, x0 * ix - pad),
            max(0, y0 * iy - pad),
            min(image.width, x1 * ix + pad),
            min(image.height, y1 * iy + pad),
        ))
        min_dim = min(crop.width, crop.height)
        if 0 < min_dim < 36:
            up_scale = min(3.0, 48.0 / min_dim)
            if crop.width * crop.height * up_scale * up_scale > MAX_CROP_PIXELS:
                up_scale = math.sqrt(MAX_CROP_PIXELS / max(1, crop.width * crop.height))
            if up_scale > 1.01:
                crop = crop.resize(
                    (max(1, int(round(crop.width * up_scale))), max(1, int(round(crop.height * up_scale)))),
                    Image.Resampling.LANCZOS,
                )
        if crop.width * crop.height > MAX_CROP_PIXELS:
            scale = (MAX_CROP_PIXELS / (crop.width * crop.height)) ** 0.5
            crop = crop.resize(
                (max(1, int(crop.width * scale)), max(1, int(crop.height * scale))),
                Image.Resampling.LANCZOS,
            )
        reader_kind = "Text" if kind == "SectionHeader" else kind
        crops.append((crop, reader_kind))

    def read(item):
        try:
            if callable(reader):
                return reader(*item), None
            if hasattr(reader, "read_region_structured"):
                return reader.read_region_structured(*item), None
            raise TypeError("vl_reader is neither callable nor structured reader")
        except Exception as exc:
            return None, exc

    if gpu_queue is not None:
        reads = gpu_queue.map_calls(read, crops)
    else:
        workers = max(1, min(int(getattr(reader, "parallel", 1) or 1), len(crops)))
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                reads = list(pool.map(read, crops))
        else:
            reads = [read(item) for item in crops]

    return fuse_vl_regions(
        page,
        selected_regions,
        reads,
        replace_all_text=(replace_all_text and page_regions is None),
        reader_identity=getattr(reader, "identity", None),
    )
