"""Region-level adaptive routing: CPU early exit vs selective VLM escalation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import re

from idp.backends.layout import normalize_layout_kind
from idp.config import RouterConfig
from idp.evidence.recovery import _bbox
from idp.input.validation import encoding_issues, is_garbled_text
from idp.processing.formula import has_math_cues
from idp.processing.vi_ocr_check import has_suspicious_vi_ocr


class RegionAction(str, Enum):
    NATIVE_KEEP = "NATIVE_KEEP"
    GLYPH_RECONSTRUCT = "GLYPH_RECONSTRUCT"
    TEXT_OCR = "TEXT_OCR"
    RULED_TABLE_OCR = "RULED_TABLE_OCR"
    VLM_FORMULA = "VLM_FORMULA"
    VLM_TABLE = "VLM_TABLE"
    VLM_TEXT = "VLM_TEXT"
    FIGURE_PRESERVE = "FIGURE_PRESERVE"
    SKIP_DECORATIVE = "SKIP_DECORATIVE"


_ACTION_PRIORITY = {
    RegionAction.RULED_TABLE_OCR: 1,
    RegionAction.VLM_TABLE: 1,
    RegionAction.FIGURE_PRESERVE: 1,
    RegionAction.VLM_FORMULA: 2,
    RegionAction.VLM_TEXT: 3,
    RegionAction.TEXT_OCR: 4,
    RegionAction.NATIVE_KEEP: 5,
    RegionAction.SKIP_DECORATIVE: 6,
}

VLM_ACTIONS = {RegionAction.VLM_FORMULA, RegionAction.VLM_TABLE, RegionAction.VLM_TEXT}


# Layout classes that are pictures but never lesson content (logos, page banners, stamps).
DECORATIVE_LAYOUT_KINDS = frozenset({"header_image", "footer_image", "seal"})
DECORATIVE_FIGURE_REASON = "decorative_layout_kind"


@dataclass(frozen=True)
class RegionTask:
    region_id: str
    kind: str
    bbox: list[float]  # Page coordinates
    action: RegionAction
    fallback: RegionAction | None = None
    reasons: list[str] = field(default_factory=list)
    source_block_ids: list[str] = field(default_factory=list)
    line_boxes: list[tuple] = field(default_factory=list)
    layout_score: float | None = None
    priority: int = 5
    budget_skipped: bool = False
    layout_order: int | None = None

    def as_dict(self) -> dict:
        data = asdict(self)
        data["action"] = self.action.value
        data["fallback"] = self.fallback.value if self.fallback else None
        return data


def _intersect_area(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _area(box) -> float:
    return max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _blocks_inside(blocks: list[dict], box: list[float], *, types: set[str] | None = None) -> list[dict]:
    out = []
    for block in blocks:
        b = block.get("bbox")
        if not b or len(b) != 4 or block.get("excluded_from_content"):
            continue
        if types is not None and block.get("block_type") not in types:
            continue
        if _intersect_area(b, box) / _area(b) > 0.5 or _intersect_area(b, box) / _area(box) > 0.5:
            out.append(block)
    return out


_TEXT_LIKE_KINDS = frozenset({"Text", "SectionHeader", "ListGroup", "Caption"})
_LINE_TYPES = frozenset({"Text", "SectionHeader", "ListGroup", "Caption"})
# A box counts as "inside" another when this share of its own area lies within it.
_CONTAINED = 0.5
# Fraction of an Equation box that must lie in a Text box for the formula to be read inline.
_INLINE_CONTAINED = 0.70
# A Text box barely larger than the Equation it holds is the same region read twice.
_SAME_REGION_AREA_RATIO = 1.15


def _contained(inner, outer) -> float:
    return _intersect_area(inner, outer) / _area(inner)


def _union_box(boxes) -> list[float]:
    boxes = list(boxes)
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


def _vertical_overlap(a, b) -> float:
    inter = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return inter / max(1e-6, min(a[3] - a[1], b[3] - b[1]))


def _row_coverage(box, parts) -> float:
    """Share of ``box``'s height covered by the vertical extents of ``parts``."""
    spans = sorted((max(box[1], p[1]), min(box[3], p[3])) for p in parts)
    covered, end = 0.0, box[1]
    for top, bottom in spans:
        top = max(top, end)
        if bottom > top:
            covered += bottom - top
            end = bottom
    return covered / max(1e-6, box[3] - box[1])


def _ocr_lines(blocks: list[dict]) -> list[dict]:
    return [
        b for b in blocks
        if b.get("block_type") in _LINE_TYPES
        and not b.get("excluded_from_content")
        and isinstance(b.get("bbox"), (list, tuple))
        and len(b["bbox"]) == 4
    ]


def _partition_layout(deduped: list[dict], skipped: set[int], lines: list[dict]) -> tuple[set[int], dict[int, list[dict]], dict[int, list[float]]]:
    """Resolve overlapping layout boxes so every OCR line belongs to exactly one region.

    PP-DocLayoutV3 (policy v3_vl16, ``filter_overlap_boxes=False``) returns paragraph boxes
    together with the line boxes inside them. Routing both reads the same pixels twice
    and lets two engines publish the same line. Each line goes to the containing text box
    with the best layout score (smaller box on ties); a box that owns no line and sits in,
    or holds, a box that does is dropped; a kept box that holds another kept box shrinks to
    its own lines. Anything inside a Table belongs to the table.
    """
    dropped: set[int] = set()
    tables = [i for i, it in enumerate(deduped) if it["kind"] == "Table" and i not in skipped]
    for i, it in enumerate(deduped):
        if i in skipped or it["kind"] == "Table":
            continue
        if it["kind"] in _TEXT_LIKE_KINDS | {"Equation"} and any(
            _contained(it["page_box"], deduped[t]["page_box"]) >= _INLINE_CONTAINED for t in tables
        ):
            dropped.add(i)

    text_idxs = [
        i for i, it in enumerate(deduped)
        if it["kind"] in _TEXT_LIKE_KINDS and i not in skipped and i not in dropped
    ]
    owned: dict[int, list[dict]] = {i: [] for i in text_idxs}
    for line in lines:
        holders = [i for i in text_idxs if _contained(line["bbox"], deduped[i]["page_box"]) > _CONTAINED]
        if not holders:
            continue
        best = max(
            holders,
            key=lambda i: (float(deduped[i].get("layout_score") or 0.0), -_area(deduped[i]["page_box"])),
        )
        owned[best].append(line)

    def nested(a: int, b: int) -> bool:
        """True when box ``a`` lies inside box ``b``."""
        return _contained(deduped[a]["page_box"], deduped[b]["page_box"]) > _CONTAINED

    with_lines = {i for i in text_idxs if owned[i]}
    empty_children: set[int] = set()
    for i in text_idxs:
        if owned[i]:
            continue
        box = deduped[i]["page_box"]
        if any(j != i and nested(i, j) for j in with_lines):
            empty_children.add(i)
            continue
        inner = [j for j in with_lines if j != i and nested(j, i)]
        # An empty parent is a second read of its children's pixels; drop it when their
        # rows cover most of its height, so no text row Tesseract missed goes with it.
        if inner and _row_coverage(box, [deduped[j]["page_box"] for j in inner]) >= 0.7:
            dropped.add(i)

    kept_text = [i for i in text_idxs if i not in dropped and i not in empty_children]
    shrunk: dict[int, list[float]] = {}
    for i in kept_text:
        if owned[i] and any(j != i and nested(j, i) for j in kept_text):
            shrunk[i] = _union_box(line["bbox"] for line in owned[i])
    # An empty child is dropped only while the final box of a kept region still covers it.
    for i in sorted(empty_children):
        box = deduped[i]["page_box"]
        if any(_contained(box, shrunk.get(j, deduped[j]["page_box"])) > _CONTAINED for j in kept_text):
            dropped.add(i)
    return dropped, owned, shrunk


def _group_lines(
    text_blocks: list[dict],
    pw: float,
    covered_by_structure: list[list[float]],
) -> list[tuple[list[float], list[dict]]]:
    """Group consecutive OCR lines (up to 7) into paragraph-like regions by geometry."""
    heights = sorted(max(1.0, float(b["bbox"][3]) - float(b["bbox"][1])) for b in text_blocks)
    median_h = heights[len(heights) // 2] if heights else 18.0
    min_v_gap = -max(10.0, 0.8 * median_h)
    max_v_gap = max(28.0, 2.8 * median_h)
    max_x_delta = max(90.0, 0.28 * pw) if pw > 0 else 170.0
    grouped: list[tuple[list[float], list[dict]]] = []
    for block in text_blocks:
        box = [float(v) for v in block["bbox"]]
        if any(_intersect_area(box, other) / _area(box) > 0.55 for other in covered_by_structure):
            continue
        if grouped:
            current, members = grouped[-1]
            overlap = max(0.0, min(current[2], box[2]) - max(current[0], box[0]))
            if (
                len(members) < 7
                and min_v_gap <= box[1] - current[3] <= max_v_gap
                and abs(current[0] - box[0]) < max_x_delta
                and overlap >= 0.65 * min(current[2] - current[0], box[2] - box[0])
            ):
                grouped[-1] = (_union_box([current, box]), members + [block])
                continue
        grouped.append((box, [block]))
    return grouped


_PROSE_WORD_RE = re.compile(r"[^\W\d_]{2,}")
_SKIPPED_MATH_BLOCK_TYPES = frozenset(
    {"PageHeader", "PageFooter", "PageNumber", "Picture", "PictureGroup", "Diagram", "Chart", "Table"}
)


def _is_native_math_candidate(block: dict) -> bool:
    bbox = block.get("bbox")
    if not bbox or len(bbox) != 4 or block.get("excluded_from_content"):
        return False
    if block.get("block_type") in _SKIPPED_MATH_BLOCK_TYPES:
        return False
    codes = {f.get("code") for f in block.get("review_flags") or []}
    return "FORMULA_TEXT_LAYER_UNVERIFIED" in codes or "FORMULA_TEXT_LAYER_FRAGMENT" in codes


def _can_merge_math_box(cb: list[float], ub: list[float], prose_boxes: list[list[float]]) -> list[float] | None:
    same_line = (
        cb[0] < ub[2] + 8.0 and ub[0] < cb[2] + 8.0
        and cb[1] < ub[3] + 2.0 and ub[1] < cb[3] + 2.0
    )
    vert_stack = (
        cb[0] < ub[2] and ub[0] < cb[2]
        and cb[1] < ub[3] + 4.0 and ub[1] < cb[3] + 4.0
    )
    if not (same_line or vert_stack):
        return None
    new_ub = [
        min(ub[0], cb[0]),
        min(ub[1], cb[1]),
        max(ub[2], cb[2]),
        max(ub[3], cb[3]),
    ]
    if (new_ub[3] - new_ub[1]) > 140.0:
        return None
    if any(_intersect_area(new_ub, pb) > 0.25 * _area(pb) for pb in prose_boxes):
        return None
    return new_ub


def _cluster_native_math_blocks(blocks: list[dict]) -> dict[int, tuple[list[int], list[float]]]:
    math_indices = [i for i, b in enumerate(blocks) if _is_native_math_candidate(b)]
    if len(math_indices) < 2:
        return {
            i: ([i], [float(v) for v in blocks[i]["bbox"]])
            for i in math_indices
        }
    math_set = set(math_indices)
    prose_boxes = [
        [float(v) for v in b["bbox"]]
        for i, b in enumerate(blocks)
        if (
            i not in math_set
            and not b.get("excluded_from_content")
            and b.get("block_type") in {"Text", "SectionHeader", "ListGroup"}
            and b.get("bbox")
            and len(b["bbox"]) == 4
            and len(_PROSE_WORD_RE.findall(b.get("text") or "")) >= 4
        )
    ]
    boxes = {i: [float(v) for v in blocks[i]["bbox"]] for i in math_indices}
    visited: set[int] = set()
    clusters: dict[int, tuple[list[int], list[float]]] = {}
    for seed in math_indices:
        if seed in visited:
            continue
        visited.add(seed)
        cluster = [seed]
        ub = list(boxes[seed])
        grew = True
        while grew:
            grew = False
            for cand in math_indices:
                if cand in visited:
                    continue
                merged_ub = _can_merge_math_box(boxes[cand], ub, prose_boxes)
                if merged_ub is not None:
                    visited.add(cand)
                    cluster.append(cand)
                    ub = merged_ub
                    grew = True
        ordered = sorted(cluster)
        primary = ordered[0]
        for idx in ordered:
            clusters[idx] = (ordered, ub) if idx == primary else ([], ub)
    return clusters


class RegionRouter:
    """Assign each page region to its cheapest sufficient backend."""

    def __init__(self, config: RouterConfig | None = None):
        self.config = config or RouterConfig()

    def route_native_page_regions(self, page: dict, *, has_vlm: bool = False) -> list[RegionTask]:
        """Route only unresolved regions on a NATIVE_ADAPTIVE page after L0 glyph rebuild."""
        tasks: list[RegionTask] = []
        vlm_enabled = has_vlm and self.config.vlm_mode != "off"
        vlm_used = 0
        blocks = page.get("blocks") or []
        math_clusters = _cluster_native_math_blocks(blocks)
        for index, block in enumerate(blocks):
            bbox = block.get("bbox")
            if not bbox or len(bbox) != 4 or block.get("excluded_from_content"):
                continue
            btype = block.get("block_type")
            bid = block.get("block_id") or f"b{index}"
            text = (block.get("text") or "").strip()
            codes = {f.get("code") for f in block.get("review_flags") or []}

            if btype in {"PageHeader", "PageFooter", "PageNumber"}:
                tasks.append(RegionTask(
                    region_id=f"nat_{index:03d}", kind=btype, bbox=list(bbox),
                    action=RegionAction.SKIP_DECORATIVE, reasons=["margin_element"],
                    source_block_ids=[bid], priority=6,
                ))
                continue

            if btype in {"Picture", "PictureGroup", "Diagram", "Chart"}:
                tasks.append(RegionTask(
                    region_id=f"nat_{index:03d}", kind=btype, bbox=list(bbox),
                    action=RegionAction.FIGURE_PRESERVE, reasons=["native_figure"],
                    source_block_ids=[bid], priority=1,
                ))
                continue

            if btype == "Table":
                if "TABLE_STRUCTURE_REVIEW" in codes:
                    tasks.append(RegionTask(
                        region_id=f"nat_{index:03d}", kind="Table", bbox=list(bbox),
                        action=RegionAction.RULED_TABLE_OCR,
                        fallback=RegionAction.VLM_TABLE if vlm_enabled else None,
                        reasons=["irregular_native_table"],
                        source_block_ids=[bid], priority=1,
                    ))
                else:
                    tasks.append(RegionTask(
                        region_id=f"nat_{index:03d}", kind="Table", bbox=list(bbox),
                        action=RegionAction.NATIVE_KEEP, reasons=["clean_native_table"],
                        source_block_ids=[bid], priority=5,
                    ))
                continue

            if index in math_clusters:
                member_idxs, cluster_box = math_clusters[index]
                if not member_idxs:
                    continue
                cluster_bids = [blocks[i].get("block_id") or f"b{i}" for i in member_idxs]
                reasons = ["unrebuilt_native_math"]
                if len(cluster_bids) > 1:
                    reasons.append("merged_native_math_fragments")
                if vlm_enabled and vlm_used < self.config.max_vlm_regions_per_page:
                    vlm_used += 1
                    tasks.append(RegionTask(
                        region_id=f"nat_{index:03d}", kind="Equation", bbox=list(cluster_box),
                        action=RegionAction.VLM_FORMULA, reasons=reasons,
                        source_block_ids=cluster_bids, priority=2,
                    ))
                else:
                    tasks.append(RegionTask(
                        region_id=f"nat_{index:03d}", kind="Equation", bbox=list(cluster_box),
                        action=RegionAction.NATIVE_KEEP,
                        reasons=["vlm_unavailable_or_budget" if vlm_enabled else "cpu_only_mode"],
                        source_block_ids=cluster_bids, priority=2,
                        budget_skipped=vlm_enabled and vlm_used >= self.config.max_vlm_regions_per_page,
                    ))
                continue

            if btype in {"Text", "ListGroup", "SectionHeader"} and (
                not text or is_garbled_text(text) or encoding_issues(text) or "TEXT_ENCODING_REVIEW" in codes
            ):
                tasks.append(RegionTask(
                    region_id=f"nat_{index:03d}", kind=btype, bbox=list(bbox),
                    action=RegionAction.TEXT_OCR,
                    fallback=RegionAction.VLM_TEXT if vlm_enabled else None,
                    reasons=["garbled_or_empty_native_block"],
                    source_block_ids=[bid], priority=4,
                ))
                continue

            tasks.append(RegionTask(
                region_id=f"nat_{index:03d}", kind=btype, bbox=list(bbox),
                action=RegionAction.NATIVE_KEEP, reasons=["clean_native_text"],
                source_block_ids=[bid], priority=5,
            ))
        return tasks

    def route_ocr_page_regions(
        self,
        page: dict,
        layout_regions: list[dict] | None,
        *,
        has_vlm: bool = False,
        image_size: tuple[int, int] | None = None,
    ) -> list[RegionTask]:
        """Route regions on an OCR page (layout-guided or grouped-line fallback)."""
        size = page.get("page_size") or [0, 0]
        pw, ph = float(size[0] or 0), float(size[1] or 0)
        iw, ih = image_size or (pw, ph)
        sx = pw / max(1.0, float(iw))
        sy = ph / max(1.0, float(ih))
        blocks = page.get("blocks") or []
        vlm_enabled = has_vlm and self.config.vlm_mode != "off"
        preproc = page.get("preprocessing") or {}
        degraded_image = bool(
            preproc.get("blurry")
            or preproc.get("low_contrast")
            or preproc.get("faint_content_only")
            or preproc.get("skew_estimate_saturated")
        )

        raw_tasks: list[RegionTask] = []
        covered_by_structure: list[list[float]] = []

        if layout_regions:
            deduped: list[dict] = []
            for raw in layout_regions:
                kind = normalize_layout_kind(raw.get("kind") or "")
                if not kind:
                    continue
                box = _bbox(raw.get("bbox"), (iw, ih))
                if box is None:
                    continue
                page_box = [box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]
                if any(_intersect_area(page_box, prev["page_box"]) / max(_area(page_box), _area(prev["page_box"])) > 0.75 for prev in deduped):
                    continue
                deduped.append({
                    "kind": kind,
                    "raw_kind": str(raw.get("kind") or "").strip().lower(),
                    "page_box": page_box,
                    "layout_score": raw.get("layout_score"),
                    "layout_order": raw.get("layout_order"),
                })

            text_like_idxs = [
                i for i, it in enumerate(deduped)
                if it["kind"] in _TEXT_LIKE_KINDS
            ]
            skipped_inline_formula_idxs: set[int] = set()
            inline_math_parent_idxs: set[int] = set()
            for fidx, fitem in enumerate(deduped):
                if fitem["kind"] != "Equation":
                    continue
                fbox = fitem["page_box"]
                fw, fh = fbox[2] - fbox[0], fbox[3] - fbox[1]
                farea = _area(fbox)
                holders = [
                    pidx for pidx in text_like_idxs
                    if pidx not in skipped_inline_formula_idxs
                    and _contained(fbox, deduped[pidx]["page_box"]) >= _INLINE_CONTAINED
                ]
                parent_idx = next(
                    (
                        pidx for pidx in holders
                        if _area(deduped[pidx]["page_box"]) >= _SAME_REGION_AREA_RATIO * farea
                    ),
                    None,
                )
                if parent_idx is not None:
                    # The VLM reads inline LaTeX as part of the text crop; a separate
                    # formula task would read the same pixels again.
                    skipped_inline_formula_idxs.add(fidx)
                    inline_math_parent_idxs.add(parent_idx)
                elif holders:
                    # Text box and formula box are the same region; keep the formula task.
                    skipped_inline_formula_idxs.update(holders)
                elif fitem.get("raw_kind") == "inline_formula" and fw < 18.0 and fh < 24.0:
                    skipped_inline_formula_idxs.add(fidx)

            ocr_lines = _ocr_lines(blocks)
            partition_dropped, owned_lines, shrunk_boxes = _partition_layout(
                deduped, skipped_inline_formula_idxs, ocr_lines
            )
            skipped_inline_formula_idxs |= partition_dropped

            for idx, item in enumerate(deduped):
                if idx in skipped_inline_formula_idxs:
                    continue
                kind = item["kind"]
                box = item["page_box"]
                if kind in {"PageHeader", "PageFooter", "PageNumber"}:
                    inside_margin = _blocks_inside(
                        blocks, box, types={"Text", "SectionHeader", "ListGroup", "Caption"}
                    )
                    raw_tasks.append(RegionTask(
                        region_id=f"lay_{idx:03d}", kind=kind, bbox=box,
                        action=RegionAction.SKIP_DECORATIVE, reasons=["layout_margin"],
                        source_block_ids=[b["block_id"] for b in inside_margin if b.get("block_id")],
                        layout_score=item["layout_score"], priority=6,
                        layout_order=item.get("layout_order"),
                    ))
                    continue
                if kind in {"Picture", "Diagram", "Chart", "PictureGroup"}:
                    covered_by_structure.append(box)
                    reasons = ["layout_figure"]
                    if item.get("raw_kind") in DECORATIVE_LAYOUT_KINDS:
                        reasons.append(DECORATIVE_FIGURE_REASON)
                    raw_tasks.append(RegionTask(
                        region_id=f"lay_{idx:03d}", kind=kind, bbox=box,
                        action=RegionAction.FIGURE_PRESERVE, reasons=reasons,
                        layout_score=item["layout_score"], priority=1,
                        layout_order=item.get("layout_order"),
                    ))
                    continue
                if kind == "Table":
                    covered_by_structure.append(box)
                    raw_tasks.append(RegionTask(
                        region_id=f"lay_{idx:03d}", kind="Table", bbox=box,
                        action=RegionAction.RULED_TABLE_OCR,
                        fallback=RegionAction.VLM_TABLE if vlm_enabled else None,
                        reasons=["layout_table"],
                        layout_score=item["layout_score"], priority=1,
                        layout_order=item.get("layout_order"),
                    ))
                    continue
                if kind == "Equation":
                    covered_by_structure.append(box)
                    inside = _blocks_inside(blocks, box, types={"Text", "Equation"})
                    raw_tasks.append(RegionTask(
                        region_id=f"lay_{idx:03d}", kind="Equation", bbox=box,
                        action=RegionAction.VLM_FORMULA if vlm_enabled else RegionAction.NATIVE_KEEP,
                        reasons=["layout_formula"] if vlm_enabled else ["layout_formula_no_vlm"],
                        source_block_ids=[b["block_id"] for b in inside if b.get("block_id")],
                        layout_score=item["layout_score"], priority=2,
                        layout_order=item.get("layout_order"),
                    ))
                    continue

                if idx in owned_lines:
                    inside = owned_lines[idx]
                    if idx in shrunk_boxes:
                        box = shrunk_boxes[idx]
                else:
                    inside = _blocks_inside(blocks, box, types=set(_LINE_TYPES))
                decision = self._decide_text_region(
                    inside,
                    box,
                    vlm_enabled=vlm_enabled,
                    degraded_image=degraded_image,
                    has_inline_formula=(idx in inline_math_parent_idxs),
                )
                reasons = decision[2] + (["layout_nested_shrunk"] if idx in shrunk_boxes else [])
                raw_tasks.append(RegionTask(
                    region_id=f"lay_{idx:03d}",
                    kind=kind,
                    bbox=box,
                    action=decision[0],
                    fallback=decision[1],
                    reasons=reasons,
                    source_block_ids=[b["block_id"] for b in inside if b.get("block_id")],
                    line_boxes=[tuple(b["bbox"]) for b in inside if b.get("bbox")],
                    layout_score=item["layout_score"],
                    priority=_ACTION_PRIORITY[decision[0]],
                    layout_order=item.get("layout_order"),
                ))
            raw_tasks = self._cover_unrouted_lines(
                raw_tasks,
                ocr_lines,
                pw=pw,
                vlm_enabled=vlm_enabled,
                degraded_image=degraded_image,
            )
        else:
            # Layout-free scan: group Tesseract lines proportionally to page/line geometry
            text_blocks = [
                b for b in blocks
                if b.get("block_type") == "Text" and not b.get("excluded_from_content") and b.get("bbox")
            ]
            for idx, (box, members) in enumerate(_group_lines(text_blocks, pw, covered_by_structure)):
                decision = self._decide_text_region(
                    members, box, vlm_enabled=vlm_enabled, degraded_image=degraded_image
                )
                raw_tasks.append(RegionTask(
                    region_id=f"grp_{idx:03d}",
                    kind="Text",
                    bbox=box,
                    action=decision[0],
                    fallback=decision[1],
                    reasons=decision[2],
                    source_block_ids=[b["block_id"] for b in members if b.get("block_id")],
                    line_boxes=[tuple(b["bbox"]) for b in members if b.get("bbox")],
                    priority=_ACTION_PRIORITY[decision[0]],
                ))

        # Apply per-page VLM region budget in priority order (Tables/Formulas before Text)
        budget = self.config.max_vlm_regions_per_page
        if self.config.vlm_mode == "full" and sum(1 for t in raw_tasks if t.action in VLM_ACTIONS) > budget:
            heights = sorted(
                max(1.0, float(b["bbox"][3]) - float(b["bbox"][1]))
                for b in blocks
                if b.get("bbox") and not b.get("excluded_from_content")
            )
            eff_median_h = heights[len(heights) // 2] if heights else 18.0
            max_merge_gap = max(28.0, 2.5 * eff_median_h)
            forbidden_boxes = list(covered_by_structure) + [
                t.bbox for t in raw_tasks if t.kind == "SectionHeader"
            ]
            ordered = sorted(raw_tasks, key=lambda t: (t.bbox[1], t.bbox[0]))
            merged_tasks: list[RegionTask] = []
            group_members = 0
            group_lines = 0
            for task in ordered:
                can_candidate = (task.action == RegionAction.VLM_TEXT and task.kind == "Text")
                if (
                    can_candidate
                    and merged_tasks
                    and merged_tasks[-1].action == RegionAction.VLM_TEXT
                    and merged_tasks[-1].kind == "Text"
                ):
                    cur = merged_tasks[-1]
                    add_lines = max(1, len(task.line_boxes))
                    cur_w = max(1.0, cur.bbox[2] - cur.bbox[0])
                    nxt_w = max(1.0, task.bbox[2] - task.bbox[0])
                    x_overlap = max(0.0, min(cur.bbox[2], task.bbox[2]) - max(cur.bbox[0], task.bbox[0]))
                    v_gap = task.bbox[1] - cur.bbox[3]
                    merged_box = [
                        min(cur.bbox[0], task.bbox[0]),
                        min(cur.bbox[1], task.bbox[1]),
                        max(cur.bbox[2], task.bbox[2]),
                        max(cur.bbox[3], task.bbox[3]),
                    ]
                    crosses_structure = any(
                        _intersect_area(merged_box, sb) / _area(sb) > 0.15 for sb in forbidden_boxes
                    )
                    if (
                        group_members < 6
                        and group_lines + add_lines <= 7
                        and -15.0 <= v_gap <= max_merge_gap
                        and x_overlap >= 0.55 * min(cur_w, nxt_w)
                        and not crosses_structure
                    ):
                        merged_tasks[-1] = RegionTask(
                            region_id=cur.region_id,
                            kind="Text",
                            bbox=merged_box,
                            action=RegionAction.VLM_TEXT,
                            fallback=cur.fallback,
                            reasons=list(dict.fromkeys([*cur.reasons, *task.reasons, "merged_full_vlm_text"])),
                            source_block_ids=list(dict.fromkeys([*cur.source_block_ids, *task.source_block_ids])),
                            line_boxes=[*cur.line_boxes, *task.line_boxes],
                            layout_score=cur.layout_score,
                            priority=cur.priority,
                            budget_skipped=False,
                        )
                        group_members += 1
                        group_lines += add_lines
                        continue
                merged_tasks.append(task)
                if can_candidate:
                    group_members = 1
                    group_lines = max(1, len(task.line_boxes))
                else:
                    group_members = 0
                    group_lines = 0
            raw_tasks = merged_tasks

        vlm_candidates = sorted(
            (i for i, t in enumerate(raw_tasks) if t.action in VLM_ACTIONS),
            key=lambda i: (raw_tasks[i].priority, raw_tasks[i].bbox[1], raw_tasks[i].bbox[0]),
        )
        final_tasks = list(raw_tasks)
        for rank, task_idx in enumerate(vlm_candidates):
            if rank >= budget:
                task = final_tasks[task_idx]
                final_tasks[task_idx] = RegionTask(
                    region_id=task.region_id,
                    kind=task.kind,
                    bbox=task.bbox,
                    action=RegionAction.NATIVE_KEEP,
                    fallback=None,
                    reasons=[*task.reasons, "vlm_budget_exhausted"],
                    source_block_ids=task.source_block_ids,
                    line_boxes=task.line_boxes,
                    layout_score=task.layout_score,
                    priority=task.priority,
                    budget_skipped=True,
                )
        return sorted(final_tasks, key=lambda t: (t.bbox[1], t.bbox[0]))

    def _cover_unrouted_lines(
        self,
        raw_tasks: list[RegionTask],
        ocr_lines: list[dict],
        *,
        pw: float,
        vlm_enabled: bool,
        degraded_image: bool,
    ) -> list[RegionTask]:
        """Give every OCR line a region: layout boxes below the detector threshold leave holes.

        Uncovered lines are grouped like a layout-free page and routed through the same
        decision as layout text. A weak (low-score) Equation box on the same row as an
        uncovered line is the same visual line split by the detector, so the two are read
        together as one text region instead of one half as LaTeX and the other not at all.
        """
        task_boxes = [t.bbox for t in raw_tasks]
        uncovered = [
            line for line in ocr_lines
            if not any(_contained(line["bbox"], box) > _CONTAINED for box in task_boxes)
        ]
        if not uncovered:
            return raw_tasks
        uncovered.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
        weak = self.config.layout_weak_score
        tasks = list(raw_tasks)
        groups: list[tuple[list[float], list[dict]]] = []
        for box, members in _group_lines(uncovered, pw, []):
            # A group box spanning an existing region would make its crop read that region again.
            if len(members) > 1 and any(_intersect_area(box, other) > 0.25 * _area(other) for other in task_boxes):
                groups.extend(([float(v) for v in m["bbox"]], [m]) for m in members)
            else:
                groups.append((box, members))
        for idx, (box, members) in enumerate(groups):
            reasons = ["layout_uncovered"]
            row_formulas = [
                t for t in tasks
                if t.kind == "Equation"
                and t.layout_score is not None
                and t.layout_score < weak
                and _vertical_overlap(t.bbox, box) >= 0.5
                and (box[3] - box[1]) <= 2.0 * max(1.0, t.bbox[3] - t.bbox[1])
            ]
            if row_formulas:
                tasks = [t for t in tasks if t not in row_formulas]
                box = _union_box([box, *(t.bbox for t in row_formulas)])
                reasons.append("weak_layout_row_merged")
            decision = self._decide_text_region(
                members,
                box,
                vlm_enabled=vlm_enabled,
                degraded_image=degraded_image,
                has_inline_formula=bool(row_formulas),
            )
            kind = "SectionHeader" if all(m.get("block_type") == "SectionHeader" for m in members) else "Text"
            tasks.append(RegionTask(
                region_id=f"unc_{idx:03d}",
                kind=kind,
                bbox=box,
                action=decision[0],
                fallback=decision[1],
                reasons=reasons + decision[2],
                source_block_ids=[
                    *(b["block_id"] for b in members if b.get("block_id")),
                    *(bid for t in row_formulas for bid in t.source_block_ids),
                ],
                line_boxes=[tuple(b["bbox"]) for b in members],
                priority=_ACTION_PRIORITY[decision[0]],
            ))
        return tasks

    def _decide_text_region(
        self,
        inside: list[dict],
        box: list[float],
        *,
        vlm_enabled: bool,
        degraded_image: bool = False,
        has_inline_formula: bool = False,
    ) -> tuple[RegionAction, RegionAction | None, list[str]]:
        if not inside:
            if vlm_enabled:
                return RegionAction.VLM_TEXT, None, ["no_ocr_lines_in_region"]
            return RegionAction.TEXT_OCR, None, ["no_ocr_lines_in_region"]

        if vlm_enabled and self.config.vlm_mode == "full":
            return RegionAction.VLM_TEXT, None, ["vlm_mode_full"]

        confs = [float(b["confidence"]) for b in inside if b.get("confidence") is not None]
        min_conf = min(confs) if confs else 0.0
        texts = [b.get("text") or "" for b in inside]
        has_math = any(has_math_cues(t) for t in texts)
        garbled = any(is_garbled_text(t) or bool(encoding_issues(t)) for t in texts)
        vi_suspicious = any(has_suspicious_vi_ocr(t) for t in texts)
        disagreed = any(
            f.get("code") in {"OCR_REGION_DISAGREEMENT", "OCR_DUAL_READ_DISAGREE", "TEXT_DISAGREEMENT"}
            for b in inside
            for f in b.get("review_flags") or []
        )

        reasons: list[str] = []
        if has_inline_formula:
            reasons.append("inline_formula_detected")
        if has_math:
            reasons.append("math_cues_detected")
        if garbled:
            reasons.append("garbled_or_encoding_issue")
        if vi_suspicious:
            reasons.append("suspicious_vi_ocr")
        if disagreed:
            reasons.append("ocr_disagreement")
        if min_conf < self.config.vlm_text_escalation_threshold:
            reasons.append("low_ocr_confidence")
        if degraded_image:
            degraded_threshold = min(
                0.95,
                max(
                    self.config.vlm_text_escalation_threshold,
                    self.config.early_exit_ocr_confidence,
                )
                + 0.05,
            )
            if min_conf < degraded_threshold:
                reasons.append("degraded_scan_image")

        if reasons:
            if vlm_enabled:
                return RegionAction.VLM_TEXT, None, reasons
            return RegionAction.TEXT_OCR, None, reasons

        if min_conf >= self.config.early_exit_ocr_confidence:
            return RegionAction.NATIVE_KEEP, None, ["cpu_ocr_early_exit_high_conf"]

        # Moderate confidence (0.78..0.85) clean prose without math cues stays on CPU
        return RegionAction.NATIVE_KEEP, None, ["cpu_ocr_early_exit_clean_prose"]
