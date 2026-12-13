"""Bridge from IDP ``canonical.json`` directly to RAG multimodal child records.

Preserves everything that flat ``pages/p*.md`` concatenation drops:
  - ``section_path`` hierarchy and ``page_number``
  - Intact ``Table`` blocks (Markdown/HTML) with ``kind="table"`` asset metadata
  - ``Picture`` / ``Diagram`` / ``Chart`` blocks with ``caption``, ``description``,
    ``visual_facts``, ``chart_data``, and authorized ``assets`` metadata
  - ``Formula`` LaTeX blocks
  - Exact ``source_spans`` so citation verification and ``PremiseAwareAnswerabilityVerifier``
    validate cleanly without losing provenance.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import re
from pathlib import Path

BRIDGE_VERSION = "idp-canonical-rag-bridge-1"

_FIGURE_TYPES = {"Picture", "Diagram", "Chart"}
_LABEL_RE = re.compile(
    r"\b((?:hình vẽ|hình|bảng|biểu đồ|sơ đồ|đồ thị|figure|fig\.?|table|chart|diagram)\s+\d+(?:\.\d+)*)\b",
    re.IGNORECASE,
)


def _extract_label(text: str, fallback: str) -> str:
    match = _LABEL_RE.search(text or "")
    return match.group(1) if match else fallback


def _safe_image_data_url(path: Path, *, max_bytes: int = 1_500_000) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        if not data or len(data) > max_bytes:
            return None
        mime, _ = mimetypes.guess_type(path.name)
        if not mime or not mime.startswith("image/"):
            mime = "image/png"
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    except OSError:
        return None


def _resolve_asset_path(raw_path: str | None, base_dir: Path | None) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate if candidate.exists() else None
    if base_dir is not None:
        resolved = (base_dir / candidate).resolve()
        try:
            resolved.relative_to(base_dir.resolve())
        except ValueError:
            return None
        if resolved.exists():
            return resolved
    return None


def _render_block_text(block: dict) -> str:
    btype = block.get("type") or block.get("block_type") or "Text"
    if btype == "Table":
        body = (block.get("markdown") or block.get("text") or block.get("table_html") or "").strip()
        caption = (block.get("caption") or "").strip()
        if caption and caption not in body:
            return f"{caption}\n{body}".strip()
        return body
    if btype in _FIGURE_TYPES:
        parts = []
        caption = (block.get("caption") or block.get("text") or "").strip()
        if caption:
            parts.append(caption)
        desc = (block.get("description") or "").strip()
        if desc and desc not in caption:
            parts.append(f"Mô tả hình ảnh: {desc}")
        visual_facts = block.get("visual_facts")
        if isinstance(visual_facts, dict) and visual_facts:
            fact_bits = [f"{k}: {v}" for k, v in visual_facts.items() if v]
            if fact_bits:
                parts.append("Chi tiết trực quan: " + "; ".join(fact_bits))
        chart_data = block.get("chart_data")
        if isinstance(chart_data, dict) and chart_data:
            parts.append("Dữ liệu biểu đồ: " + json.dumps(chart_data, ensure_ascii=False)[:600])
        return "\n".join(parts).strip()
    if btype == "Formula":
        text = (block.get("text") or "").strip()
        latex = [str(item).strip() for item in (block.get("latex") or ()) if str(item).strip()]
        if latex and all(expr not in text for expr in latex):
            joined = " ; ".join(latex)
            return f"{text}\n$${joined}$$".strip() if text else f"$${joined}$$"
        return text or (block.get("markdown") or "").strip()
    return (block.get("markdown") or block.get("text") or "").strip()


def _block_assets(
    block: dict,
    *,
    source_id: str,
    page_number: int,
    base_dir: Path | None,
    include_image_data_urls: bool,
) -> list[dict]:
    btype = block.get("type") or block.get("block_type") or "Text"
    if btype not in _FIGURE_TYPES and btype != "Table":
        return []
    if block.get("figure_kind") == "decorative":
        return []
    block_id = str(block.get("block_id") or f"p{page_number}_b{block.get('order', 0)}")
    caption = (block.get("caption") or block.get("text") or "").strip()[:240]
    kind = "table" if btype == "Table" else btype.lower()
    if kind == "picture":
        kind = "figure"
    default_label = f"Bảng trang {page_number}" if kind == "table" else f"Hình trang {page_number}"
    label = _extract_label(caption or (block.get("description") or ""), default_label)

    raw_paths = []
    if block.get("block_crop_path"):
        raw_paths.append(block["block_crop_path"])
    for p in block.get("asset_paths") or ():
        if p and p not in raw_paths:
            raw_paths.append(p)

    # Tables may not have a cropped image; still emit a grounded table asset so
    # `media_refs` can reference the table on page N cleanly.
    if kind == "table" and not raw_paths:
        return [{
            "asset_id": f"{source_id}:p{page_number}:{block_id}",
            "kind": "table",
            "label": label,
            "page": page_number,
            "caption": caption or label,
        }]

    out = []
    for idx, raw_p in enumerate(raw_paths):
        resolved = _resolve_asset_path(raw_p, base_dir)
        storage_key = raw_p
        if resolved is not None and base_dir is not None:
            try:
                storage_key = resolved.relative_to(base_dir.resolve()).as_posix()
            except ValueError:
                storage_key = resolved.name
        asset = {
            "asset_id": f"{source_id}:p{page_number}:{block_id}" + (f"_{idx}" if idx else ""),
            "kind": kind,
            "label": label,
            "page": page_number,
            "caption": caption or (block.get("description") or "")[:200] or label,
            "storage_key": storage_key,
        }
        if include_image_data_urls and resolved is not None:
            data_url = _safe_image_data_url(resolved)
            if data_url:
                asset["image_url"] = data_url
        out.append(asset)
    return out


_PAGE_NUM_RE = re.compile(r"^(?:[-–—\s]*(?:trang|page|tr\.?)\s*[:.]?\s*\d+(?:\s*/\s*\d+)?[-–—\s]*|\d{1,4})$", re.IGNORECASE)


def _line_fingerprint(line: str) -> str:
    s = _PAGE_NUM_RE.sub("trang #", line.strip())
    s = re.sub(r"\s+", " ", s).casefold()
    return s


def _repeating_header_footer_lines(pages: list[dict], *, min_pages: int = 3, ratio: float = 0.6) -> set[str]:
    """Identify short boilerplate lines (ad banners, hotlines, page headers) repeated across pages."""
    if len(pages) < min_pages:
        return set()
    page_counts: dict[str, int] = {}
    for page in pages:
        seen_on_page: set[str] = set()
        for block in page.get("blocks") or ():
            if block.get("excluded") or block.get("excluded_from_content"):
                continue
            btype = block.get("type") or block.get("block_type") or "Text"
            if btype in _FIGURE_TYPES or btype == "Table" or btype == "Formula":
                continue
            raw_text = (block.get("text") or block.get("markdown") or "").strip()
            for raw_line in raw_text.splitlines():
                stripped = raw_line.strip()
                if not stripped or len(stripped) > 260 or stripped.startswith("|") or "$$" in stripped:
                    continue
                fp = _line_fingerprint(stripped)
                if len(fp) >= 4:
                    seen_on_page.add(fp)
        for fp in seen_on_page:
            page_counts[fp] = page_counts.get(fp, 0) + 1
    threshold = max(min_pages, int(len(pages) * ratio + 0.9999))
    return {fp for fp, count in page_counts.items() if count >= threshold}


def _strip_repeating_lines(text: str, repeated_fps: set[str]) -> str:
    if not repeated_fps or not text:
        return text
    kept = [
        line for line in text.splitlines()
        if not line.strip() or _line_fingerprint(line) not in repeated_fps
    ]
    return "\n".join(kept).strip()


def canonical_to_rag_chunks(
    canonical: dict | str | Path,
    *,
    source_id: str,
    title: str = "",
    base_dir: str | Path | None = None,
    max_chunk_chars: int = 1400,
    include_image_data_urls: bool = False,
    strip_repeating_headers: bool = True,
) -> list[dict]:
    """Convert IDP ``canonical.json`` into RAG child records with preserved tables & assets."""
    if isinstance(canonical, (str, Path)):
        canonical_path = Path(canonical)
        if base_dir is None:
            base_dir = canonical_path.parent
        canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
    if not isinstance(canonical, dict) or not isinstance(canonical.get("pages"), list):
        raise ValueError("canonical must be a dict with a 'pages' list")

    base_path = Path(base_dir).resolve() if base_dir is not None else None
    doc_title = title or Path(str(canonical.get("source_path") or source_id)).stem
    pages = canonical.get("pages") or []
    repeated_fps = _repeating_header_footer_lines(pages) if strip_repeating_headers else set()
    chunks: list[dict] = []
    char_cursor = 0

    def _flush(buf_texts: list[str], buf_assets: list[dict], section_path: list[str], page_num: int):
        nonlocal char_cursor
        body = "\n\n".join(t for t in buf_texts if t).strip()
        if not body:
            return
        idx = len(chunks) + 1
        cid = f"{source_id}:c{idx:04d}"
        sec_path = list(section_path) if section_path else [doc_title, f"Trang {page_num}"]
        sec_id = f"p{page_num}:" + "/".join(sec_path)
        end_cursor = char_cursor + len(body)
        record = {
            "id": cid,
            "source_id": source_id,
            "section_id": sec_id,
            "section_path": sec_path,
            "page_number": page_num,
            "text": body,
            "child_ids": [cid],
            "source_spans": [{
                "start": 0,
                "end": len(body),
                "source_start": char_cursor,
                "source_end": end_cursor,
            }],
        }
        if buf_assets:
            record["assets"] = buf_assets
        chunks.append(record)
        char_cursor = end_cursor + 2

    for page in canonical.get("pages") or ():
        page_num = int(page.get("page_number") or 1)
        cur_texts: list[str] = []
        cur_assets: list[dict] = []
        cur_section: list[str] = []
        cur_len = 0

        for block in page.get("blocks") or ():
            if block.get("excluded") or block.get("excluded_from_content"):
                continue
            btype = block.get("type") or block.get("block_type") or "Text"
            if btype in _FIGURE_TYPES and block.get("figure_kind") == "decorative":
                continue
            rendered = _render_block_text(block)
            if repeated_fps and btype not in _FIGURE_TYPES and btype != "Table" and btype != "Formula":
                rendered = _strip_repeating_lines(rendered, repeated_fps)
            b_assets = _block_assets(
                block,
                source_id=source_id,
                page_number=page_num,
                base_dir=base_path,
                include_image_data_urls=include_image_data_urls,
            )
            if not rendered and not b_assets:
                continue
            if not rendered and b_assets:
                rendered = f"[{b_assets[0]['label']} - Trang {page_num}]"

            sec_path = [str(s).strip() for s in (block.get("section_path") or ()) if str(s).strip()]
            if not sec_path:
                sec_path = [doc_title, f"Trang {page_num}"]
            elif sec_path[0] != doc_title:
                sec_path = [doc_title, *sec_path]

            # Keep tables and figures atomic on their own chunk boundary when current buffer is already populated.
            is_atomic = btype in _FIGURE_TYPES or btype == "Table"
            section_changed = bool(cur_section and sec_path != cur_section)
            exceeds_budget = bool(cur_texts and (cur_len + len(rendered) + 2 > max_chunk_chars))
            if section_changed or exceeds_budget or (is_atomic and cur_texts and cur_len > max_chunk_chars // 2):
                _flush(cur_texts, cur_assets, cur_section, page_num)
                cur_texts, cur_assets, cur_len = [], [], 0

            cur_section = sec_path
            cur_texts.append(rendered)
            cur_assets.extend(b_assets)
            cur_len += len(rendered) + 2

            if is_atomic and cur_len >= max_chunk_chars // 2:
                _flush(cur_texts, cur_assets, cur_section, page_num)
                cur_texts, cur_assets, cur_len = [], [], 0

        _flush(cur_texts, cur_assets, cur_section, page_num)

    return chunks


__all__ = ["BRIDGE_VERSION", "canonical_to_rag_chunks"]
