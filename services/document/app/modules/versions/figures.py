"""Figure images of a version (question figures, §P3; Tutor citations).

A figure is a canonical block of a visual type. For a PDF its image is cropped
on demand from the stored original by the block's page bbox. A DOCX, PPTX,
Markdown or HTML original has no page to crop: the IDP already extracted each
embedded picture to the version's ``assets/`` directory, so the image is that
stored file re-encoded as a bounded PNG. Either way nothing is copied anywhere
else, so a figure follows the document's access rules exactly: callers check the
class grant / owner library first, and a revoked or deleted document simply
stops serving its figures.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import unicodedata
from collections import OrderedDict
from typing import Any
from uuid import UUID

from app.common.errors import AppError
from app.common.storage import KEY_PART, WINDOWS_DEVICE, StorageBackend, StorageIntegrityError

FIGURE_BLOCK_TYPES = frozenset({"Picture", "PictureGroup", "Diagram", "Chart"})
# A figure smaller than this (in page points) is an icon, bullet or logo, not content.
MIN_FIGURE_SIDE = 40.0
RENDER_ZOOM = 2.0
MAX_RENDER_SIDE = 1600
_CACHE_SIZE = 64
MAX_ASSET_BYTES = 20 * 1024 * 1024
MAX_ASSET_PIXELS = 40_000_000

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
    """The servable figure ``block_id``; decorative pictures (logos, banners) are not served."""
    for number, page_size, block in iter_figures(artifact):
        if block["block_id"] == block_id:
            if block.get("figure_kind") == "decorative":
                return None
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


def asset_relative_path(value: Any) -> str | None:
    """Path of an IDP asset relative to the version's ``assets/`` directory.

    The Canonical keeps the worker's path (``/tmp/…/assets/media/image1.png``); the worker
    directory is gone but the same relative path was uploaded under the version prefix.
    """
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    parts = value.replace("\\", "/").split("/")
    indexes = [i for i, part in enumerate(parts) if part == "assets"]
    if not indexes:
        return None
    rest = parts[indexes[-1] + 1 :]
    if not rest or any(part in ("", ".", "..") or part.startswith("~") for part in rest):
        return None
    return "/".join(rest)


_UNSAFE_KEY_CHARS = re.compile(r"[^a-zA-Z0-9_.-]+")


def _safe_key_part(part: str) -> str:
    if (
        KEY_PART.fullmatch(part)
        and not part.endswith(".")
        and not WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0])
    ):
        return part
    # "ảnh minh họa 1.png" -> "anh_minh_hoa_1-<hash>.png": readable, collision-free.
    stem, dot, ext = part.rpartition(".")
    if not dot or not stem or not re.fullmatch(r"[A-Za-z0-9]{1,8}", ext):
        stem, ext = part, ""
    folded = unicodedata.normalize("NFKD", stem.replace("đ", "d").replace("Đ", "D"))
    ascii_stem = _UNSAFE_KEY_CHARS.sub("_", folded.encode("ascii", "ignore").decode()).strip("._-")
    digest = hashlib.sha256(part.encode("utf-8")).hexdigest()[:10]
    safe = f"{ascii_stem[:80] or 'asset'}-{digest}"
    return f"{safe}.{ext.lower()}" if ext else safe


def storage_asset_path(relative: str) -> str:
    """Storage form of an asset path: each part made a valid key part, unchanged if it is.

    Pictures in DOCX/PPTX may be named with spaces or Vietnamese letters; the worker
    uploads and the figure endpoint reads them under this same normalized path.
    """
    return "/".join(_safe_key_part(part) for part in relative.split("/"))


def asset_prefix(version: Any) -> str:
    return f"canonical/{version.document_id}/{version.id}/assets"


def find_asset_figure(artifact: dict[str, Any], block_id: str) -> str | None:
    """Relative asset path of the figure ``block_id``, or ``None`` when it has no stored image."""
    for page in artifact.get("pages") or []:
        if not isinstance(page, dict):
            continue
        for block in page.get("blocks") or []:
            if not (isinstance(block, dict) and block.get("block_id") == block_id):
                continue
            if (
                block.get("type") not in FIGURE_BLOCK_TYPES
                or block.get("excluded")
                or block.get("excluded_from_content")
                or block.get("figure_kind") == "decorative"
            ):
                return None
            for raw in block.get("asset_paths") or []:
                relative = asset_relative_path(raw)
                if relative is not None:
                    return relative
            return None
    return None


def render_asset_png(storage: StorageBackend, version: Any, relative: str) -> bytes:
    """The stored picture as a PNG whose longer side is at most ``MAX_RENDER_SIDE``."""
    from PIL import Image

    # Assets live under the prefix of the first Canonical save (processing._save_canonical).
    # A reviewed Canonical is re-saved under a new key (service._save_updated_canonical) but
    # keeps pointing at the same assets, so the key must not be derived from it.
    key = f"{asset_prefix(version)}/{storage_asset_path(relative)}"
    try:
        with storage.open_stream(key) as stream:
            raw = stream.read(MAX_ASSET_BYTES + 1)
    except (FileNotFoundError, StorageIntegrityError, OSError, ValueError) as exc:
        raise AppError(404) from exc
    if not raw or len(raw) > MAX_ASSET_BYTES:
        raise AppError(404)
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_ASSET_PIXELS:
                raise AppError(404)
            image.load()
            flat = image.convert("RGBA")
    except AppError:
        raise
    except Exception as exc:  # unsupported (EMF, SVG) or corrupt picture
        raise AppError(404) from exc
    background = Image.new("RGB", flat.size, (255, 255, 255))
    background.paste(flat, mask=flat.getchannel("A"))
    background.thumbnail((MAX_RENDER_SIDE, MAX_RENDER_SIDE))
    out = io.BytesIO()
    background.save(out, format="PNG", optimize=True)
    return out.getvalue()


def figure_png(
    storage: StorageBackend, version: Any, block_id: str, *, read_original, load_canonical
) -> bytes:
    """PNG for ``block_id`` of a SUCCESS version, cached per version.

    PDF originals are cropped by bbox; other formats serve the stored extracted picture.
    """
    if version.processing_status != "SUCCESS":
        raise AppError(404)
    is_pdf = str(version.mime_type or "").endswith("pdf")
    # A reviewed version gets a new Canonical: cached crops of the old one must not serve.
    key = (version.id, getattr(version, "canonical_sha256", None), block_id)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    artifact = json.loads(load_canonical(storage, version))
    if is_pdf:
        found = find_figure(artifact, block_id)
        if found is None:
            raise AppError(404)
        page_number, page_size, block = found
        bbox = _bbox(block.get("bbox"))
        assert bbox is not None
        with read_original(storage, version) as stream:
            pdf_bytes = stream.read()
        png = render_figure_png(pdf_bytes, page_number, bbox, page_size)
    else:
        relative = find_asset_figure(artifact, block_id)
        if relative is None:
            raise AppError(404)
        png = render_asset_png(storage, version, relative)
    with _cache_lock:
        _cache[key] = png
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return png
