"""Vector-drawn figures on native PDF pages (graphs, geometry, variation-table arrows).

Native extraction only turned embedded raster images into ``Picture`` blocks, so a function
graph or a geometry figure drawn with PDF paths was invisible: it produced no figure, and
its axis labels ("O", "x", "-2") leaked into the text as stray lines. This module finds
those figures from the page's vector paths alone (no model, deterministic):

* A path is *figure-like* when a real share of its stroke length is diagonal or curved
  (a plot, an arrow, a triangle, a circle). Frames, rules, underlines, fraction bars and
  table grids are axis-aligned and never qualify on their own.
* Paths that touch are clustered; a cluster becomes a figure when it holds a figure-like
  path and is at least ``MIN_FIGURE_SIDE`` on both sides (axes and grid lines join the
  cluster of the plot they belong to).
* Short text lines inside or right next to the figure are its labels: they are moved into
  the figure (``visual_labels``) instead of being read as body text.

The page crop is served by the Document service from the original PDF by bbox, so no
image file is written here.
"""

from __future__ import annotations

import math
import re
from typing import Any

# Page points. Larger than the 40pt cut used by projection and Document figures: vector
# icons and bullets of slides sit around 30-55pt, exam graphs and geometry are 80pt and up.
MIN_FIGURE_SIDE = 60.0
_MIN_PATH_MIN_SIDE = 8.0
_MIN_PATH_MAX_SIDE = 20.0
_MIN_DIAGONAL_LENGTH = 30.0
_MIN_DIAGONAL_SHARE = 0.25
_AXIS_TOLERANCE = 1.5  # a segment within this many points of horizontal/vertical is axis-aligned
_CLUSTER_GAP = 4.0
_MAX_PAGE_SHARE = 0.8
_MARGIN_BAND = 0.06
# Clustering is quadratic in the worst case; a page with more paths than this is vector art
# or a map covering the page, which is not cropped as a figure anyway.
MAX_DRAWINGS = 4000
_LABEL_NEAR = 12.0
_LABEL_NEAR_MAX_CHARS = 4
# Answer options printed right under a figure ("A. 3", "B. (0;4)") are never its labels.
_ANSWER_OPTION = re.compile(r"^\s*[A-Da-d]\s*[.):]")
# A shape holding this many words is a text box (rounded callout, SmartArt), not a figure.
# Graph and geometry labels are symbols and numbers ("x", "O", "-2", "f(x)", "60°").
_TEXT_BOX_WORDS = 6
_WORD = re.compile(r"[^\W\d_]{3,}")
# Text inside a figure longer than this is prose drawn in a shape (SmartArt, callouts): keep it as text.
_LABEL_INSIDE_MAX_CHARS = 12
# The diagonal/curved strokes must span this share of the cluster in both directions: a
# diamond bullet at the end of a coloured menu bar is figure-like but is not the bar's content.
_MIN_STROKE_SPAN = 0.3
_LABEL_INSIDE_SHARE = 0.8


def _point(value: Any) -> tuple[float, float] | None:
    try:
        return float(value.x), float(value.y)
    except AttributeError:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, IndexError, ValueError):
            return None


def _rect(value: Any) -> list[float] | None:
    try:
        box = [float(value.x0), float(value.y0), float(value.x1), float(value.y1)]
    except AttributeError:
        try:
            box = [float(v) for v in value]
        except (TypeError, ValueError):
            return None
    if len(box) != 4 or not all(math.isfinite(v) for v in box):
        return None
    return box


def _segment(p: tuple[float, float], q: tuple[float, float]) -> tuple[float, bool]:
    dx, dy = abs(q[0] - p[0]), abs(q[1] - p[1])
    length = math.hypot(dx, dy)
    return length, dx > _AXIS_TOLERANCE and dy > _AXIS_TOLERANCE


def path_strokes(drawing: dict) -> tuple[float, float]:
    """``(total, diagonal_or_curved)`` stroke length of one PyMuPDF drawing."""
    total = diagonal = 0.0
    for item in drawing.get("items") or ():
        if not item:
            continue
        op = item[0]
        if op == "l" and len(item) >= 3:
            p, q = _point(item[1]), _point(item[2])
            if p and q:
                length, diag = _segment(p, q)
                total += length
                diagonal += length if diag else 0.0
        elif op == "c" and len(item) >= 5:
            points = [pt for v in item[1:5] if (pt := _point(v)) is not None]
            if len(points) == 4:
                chord = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))
                straight, slanted = _segment(points[0], points[3])
                total += chord
                # A curve whose control points leave the chord bends: count it as curved.
                diagonal += chord if chord > straight * 1.02 or slanted else 0.0
        elif op == "re" and len(item) >= 2:
            box = _rect(item[1])
            if box:
                total += 2 * ((box[2] - box[0]) + (box[3] - box[1]))
        elif op == "qu" and len(item) >= 2:
            quad = item[1]
            points = [pt for name in ("ul", "ur", "lr", "ll") if (pt := _point(getattr(quad, name, None))) is not None]
            if len(points) == 4:
                for a, b in zip(points, points[1:] + points[:1]):
                    length, diag = _segment(a, b)
                    total += length
                    diagonal += length if diag else 0.0
    return total, diagonal


def is_figure_path(drawing: dict) -> bool:
    box = _rect(drawing.get("rect"))
    if box is None:
        return False
    w, h = box[2] - box[0], box[3] - box[1]
    if min(w, h) < _MIN_PATH_MIN_SIDE or max(w, h) < _MIN_PATH_MAX_SIDE:
        return False
    total, diagonal = path_strokes(drawing)
    return diagonal >= _MIN_DIAGONAL_LENGTH and total > 0 and diagonal >= _MIN_DIAGONAL_SHARE * total


def _touch(a: list[float], b: list[float], gap: float) -> bool:
    return a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]


def _union(a: list[float], b: list[float]) -> list[float]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap(a: list[float], b: list[float]) -> float:
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]) if _touch(a, b, 0) else 0.0


def vector_figure_boxes(drawings: list[dict], page_width: float, page_height: float) -> list[list[float]]:
    """Bounding boxes of vector figures among a page's drawings (reading order not implied)."""
    page_area = max(1.0, page_width * page_height)
    if len(drawings) > MAX_DRAWINGS:
        return []
    items: list[tuple[list[float], bool]] = []
    for drawing in drawings:
        box = _rect(drawing.get("rect"))
        if box is None:
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        if w >= 0.85 * page_width and h <= 3:  # page-wide rule
            continue
        if w >= 0.9 * page_width and h >= 0.9 * page_height:  # page frame
            continue
        items.append((box, is_figure_path(drawing)))

    # cluster: (box of all paths, box of figure-like paths or None)
    clusters: list[tuple[list[float], list[float] | None]] = []

    def join(a: list[float] | None, b: list[float] | None) -> list[float] | None:
        return b if a is None else a if b is None else _union(a, b)

    for box, figure_like in items:
        merged_box, merged_strokes = list(box), (list(box) if figure_like else None)
        keep: list[tuple[list[float], list[float] | None]] = []
        for other_box, other_strokes in clusters:
            if _touch(merged_box, other_box, _CLUSTER_GAP):
                merged_box, merged_strokes = _union(merged_box, other_box), join(merged_strokes, other_strokes)
            else:
                keep.append((other_box, other_strokes))
        clusters = [*keep, (merged_box, merged_strokes)]
    changed = True
    while changed:  # unions can make earlier clusters touch
        changed = False
        out: list[tuple[list[float], list[float] | None]] = []
        for box, strokes in clusters:
            for i, (other, other_strokes) in enumerate(out):
                if _touch(box, other, _CLUSTER_GAP):
                    out[i] = (_union(box, other), join(strokes, other_strokes))
                    changed = True
                    break
            else:
                out.append((box, strokes))
        clusters = out

    figures = []
    for box, strokes in clusters:
        w, h = box[2] - box[0], box[3] - box[1]
        if strokes is None or w < MIN_FIGURE_SIDE or h < MIN_FIGURE_SIDE:
            continue
        if (strokes[2] - strokes[0]) < _MIN_STROKE_SPAN * w or (strokes[3] - strokes[1]) < _MIN_STROKE_SPAN * h:
            continue
        if _area(box) > _MAX_PAGE_SHARE * page_area:
            continue
        if box[3] <= _MARGIN_BAND * page_height or box[1] >= (1 - _MARGIN_BAND) * page_height:
            continue
        figures.append(box)
    return figures


def attach_labels(
    figures: list[list[float]], text_entries: list[dict], *, inside_max_chars: int | None = _LABEL_INSIDE_MAX_CHARS
) -> tuple[list[dict], set[int]]:
    """Grow each figure over its labels.

    Returns ``(figure_entries, label_indexes)``: one ``{"bbox", "labels"}`` per figure and the
    indexes of ``text_entries`` that became labels (they are no longer body text).
    """
    taken: set[int] = set()
    out = []
    for figure in figures:
        box = list(figure)
        labels: list[dict] = []
        for index, entry in enumerate(text_entries):
            if index in taken:
                continue
            text = (entry.get("text") or "").strip()
            tb = _rect(entry.get("bbox"))
            if not text or tb is None:
                continue
            if _ANSWER_OPTION.match(text):
                continue
            inside = _overlap(tb, figure) >= _LABEL_INSIDE_SHARE * max(1.0, _area(tb))
            near = _touch(tb, figure, _LABEL_NEAR) and len(text) <= _LABEL_NEAR_MAX_CHARS
            if (inside and (inside_max_chars is None or len(text) <= inside_max_chars)) or near:
                taken.add(index)
                labels.append({"text": text, "bbox": tb})
                box = _union(box, tb)
        out.append({"bbox": box, "labels": labels})
    return out, taken


def page_vector_figures(
    page, text_entries: list[dict], *, exclude: list[list[float]] = ()
) -> tuple[list[dict], set[int]]:
    """Vector figures of a PyMuPDF ``page`` plus the text entries that are their labels.

    ``exclude`` holds boxes already owned by another block (raster images): a cluster
    mostly inside one of them is that picture's frame, not a new figure.
    """
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001 - a broken content stream must not fail the page
        return [], set()
    width, height = float(page.rect.width), float(page.rect.height)
    boxes = [
        box for box in vector_figure_boxes(drawings, width, height)
        if not any(_overlap(box, other) >= 0.6 * _area(box) for other in exclude)
        and not is_text_box(box, text_entries)
    ]
    return attach_labels(boxes, text_entries)


def is_text_box(box: list[float], text_entries: list[dict]) -> bool:
    """True when the shape frames words rather than symbol labels."""
    words = 0
    for entry in text_entries:
        tb = _rect(entry.get("bbox"))
        if tb is not None and _overlap(tb, box) >= _LABEL_INSIDE_SHARE * max(1.0, _area(tb)):
            words += len(_WORD.findall(entry.get("text") or ""))
    return words >= _TEXT_BOX_WORDS


_FIGURE_TYPES = frozenset({"Picture", "PictureGroup", "Diagram", "Chart"})
_LABEL_TYPES = frozenset({"Text", "Caption"})
_MAX_GRAFT_PAGE_SHARE = 0.8


def graft_native_figures(blocks: list[dict], figures: list[dict], page_id: int, page_area: float) -> list[dict]:
    """Add figures found in a PDF's own objects to the OCR blocks of the same page.

    A digital PDF whose text layer is unreadable (e.g. MathType private-use glyphs) is
    OCR'd from pixels, and without a layout detector OCR yields no figure at all. Its
    drawings and embedded images are still exact, so the figures found by native
    extraction are kept; OCR lines that sit inside a figure become its labels.
    A figure already covered by a figure block (layout detector) is not added twice.
    """
    out = list(blocks)
    existing = [b["bbox"] for b in out if b.get("block_type") in _FIGURE_TYPES and b.get("bbox")]
    added = 0
    for figure in figures:
        box = _rect(figure.get("bbox"))
        if box is None or _area(box) > _MAX_GRAFT_PAGE_SHARE * max(1.0, page_area):
            continue
        if any(_overlap(box, other) >= 0.5 * min(_area(box), max(1.0, _area(other))) for other in existing):
            continue
        candidates = [
            i for i, b in enumerate(out)
            if b.get("block_type") in _LABEL_TYPES and b.get("bbox") and (b.get("text") or "").strip()
        ]
        # OCR text inside an embedded image was read from its pixels: it is the image's own
        # text whatever its length. Inside a vector figure, long text is prose drawn over it.
        raster = bool(figure.get("asset_paths"))
        grown, taken = attach_labels(
            [box], [out[i] for i in candidates], inside_max_chars=None if raster else _LABEL_INSIDE_MAX_CHARS
        )
        absorbed = {candidates[pos] for pos in taken}
        block = dict(figure)
        added += 1
        block["block_id"] = f"p{page_id:04d}_nfig_{added:02d}"
        block["bbox"] = grown[0]["bbox"]
        block["visual_labels"] = grown[0]["labels"]
        block.pop("order", None)
        out = [b for i, b in enumerate(out) if i not in absorbed]
        out.append(block)
        existing.append(block["bbox"])
    return out
