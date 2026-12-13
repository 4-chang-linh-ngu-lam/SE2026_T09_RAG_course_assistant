"""Figure images cropped from a version's original PDF (question figures, §P3).

A figure is a canonical block of a visual type with a page bbox. Its image is
rendered on demand from the stored original, so it follows the document's
access rules exactly: callers check the class grant / owner library first, and
a revoked or deleted document simply stops serving its figures.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from typing import Any
from uuid import UUID

from app.common.errors import AppError
from app.common.storage import StorageBackend

FIGURE_BLOCK_TYPES = frozenset({"Picture", "PictureGroup", "Diagram", "Chart"})
# A figure smaller than this (in page points) is an icon, bullet or logo, not content.
MIN_FIGURE_SIDE = 40.0
RENDER_ZOOM = 2.0
MAX_RENDER_SIDE = 1600
_CACHE_SIZE = 64

_cache: OrderedDict[tuple[UUID, str], bytes] = OrderedDict()
_cache_lock = threading.Lock()


def _page_number(page: dict[str, Any], fallback: int) -> int:
    for key in ("page_number", "page_id"):
        value = page.get(key)
        if isinstance(value, int) and value >= 1:
            return value
    return fallback


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if x2 - x1 < MIN_FIGURE_SIDE or y2 - y1 < MIN_FIGURE_SIDE:
        return None
    return x1, y1, x2, y2


def iter_figures(artifact: dict[str, Any]):
    """Yield ``(page_number, page_size, block)`` for every renderable figure block."""
    for index, page in enumerate(artifact.get("pages") or [], start=1):
        if not isinstance(page, dict):
            continue
        number = _page_number(page, index)
        for block in page.get("blocks") or []:
            if (
                isinstance(block, dict)
                and block.get("type") in FIGURE_BLOCK_TYPES
                and isinstance(block.get("block_id"), str)
                and not (block.get("excluded") or block.get("excluded_from_content"))
                and _bbox(block.get("bbox")) is not None
            ):
                yield number, page.get("page_size"), block


def find_figure(artifact: dict[str, Any], block_id: str):
    for number, page_size, block in iter_figures(artifact):
        if block["block_id"] == block_id:
            return number, page_size, block
    return None


def render_figure_png(
    pdf_bytes: bytes, page_number: int, bbox: tuple[float, float, float, float], page_size: Any
) -> bytes:
    import pymupdf

    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise AppError(404) from exc
    with doc:
        if not 1 <= page_number <= doc.page_count:
            raise AppError(404)
        page = doc[page_number - 1]
        rect = page.rect
        sx = sy = 1.0
        if isinstance(page_size, (list, tuple)) and len(page_size) == 2:
            try:
                width, height = float(page_size[0]), float(page_size[1])
            except (TypeError, ValueError):
                width = height = 0.0
            if width > 0 and height > 0:
                sx, sy = rect.width / width, rect.height / height
        x1, y1, x2, y2 = bbox
        margin = 4.0
        clip = (
            pymupdf.Rect(x1 * sx - margin, y1 * sy - margin, x2 * sx + margin, y2 * sy + margin)
            & rect
        )
        if clip.is_empty or clip.width < 8 or clip.height < 8:
            raise AppError(404)
        zoom = min(RENDER_ZOOM, MAX_RENDER_SIDE / max(clip.width, clip.height))
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
        return pixmap.tobytes("png")


def figure_png(
    storage: StorageBackend, version: Any, block_id: str, *, read_original, load_canonical
) -> bytes:
    """PNG for ``block_id`` of a SUCCESS version (PDF originals only), cached per version."""
    if version.processing_status != "SUCCESS":
        raise AppError(404)
    if not str(version.mime_type or "").endswith("pdf"):
        raise AppError(404)
    key = (version.id, block_id)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    artifact = json.loads(load_canonical(storage, version))
    found = find_figure(artifact, block_id)
    if found is None:
        raise AppError(404)
    page_number, page_size, block = found
    bbox = _bbox(block.get("bbox"))
    assert bbox is not None
    with read_original(storage, version) as stream:
        pdf_bytes = stream.read()
    png = render_figure_png(pdf_bytes, page_number, bbox, page_size)
    with _cache_lock:
        _cache[key] = png
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return png
