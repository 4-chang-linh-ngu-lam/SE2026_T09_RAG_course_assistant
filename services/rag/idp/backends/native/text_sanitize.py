"""Ingest-time defense against hidden PDF/DOCX text and invisible Unicode smuggling.

Self-contained under ``idp/`` so ``services/document`` can package ``idp/`` without
importing ``rag.citations``. Preserves mathematical invisible operators U+2061..U+2064
(Function Application, Invisible Times, Invisible Separator, Invisible Plus) used in
Vietnamese math textbooks.
"""

from __future__ import annotations

import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

# Zero-width, BiDi overrides, BOM, and Unicode Tags (U+E0000..U+E007F).
# Intentionally EXCLUDES U+2061..U+2064 (invisible math operators).
INVISIBLE_SMUGGLING_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060\u2065-\u2069\ufeff\U000e0000-\U000e007f]+"
)

_MIN_VISIBLE_PDF_PT = 2.0
_MIN_VISIBLE_DOCX_HALF_PT = 4  # <= 2pt
_NEAR_WHITE_RGB_THRESHOLD = 248
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_WORD_NS}}}"


def strip_invisible_unicode(text: str) -> tuple[str, int]:
    """Strip invisible smuggling characters while preserving math operators U+2061..U+2064."""
    if not isinstance(text, str) or not text:
        return text, 0
    cleaned = INVISIBLE_SMUGGLING_RE.sub("", text)
    return cleaned, len(text) - len(cleaned)


def is_hidden_pdf_span(span: dict) -> bool:
    """Return True for micro-font (< 2pt) or near-white PDF spans (white-on-white injection)."""
    try:
        size = float(span.get("size", 0))
    except (TypeError, ValueError):
        size = 0.0
    if size < _MIN_VISIBLE_PDF_PT:
        return True
    # Fully transparent text (PyMuPDF reports span opacity as ``alpha`` 0..255). Render
    # mode 3 is NOT treated as hidden: it is the text layer of every OCR'd scan.
    alpha = span.get("alpha")
    if isinstance(alpha, (int, float)) and not isinstance(alpha, bool) and alpha <= 0:
        return True
    color = span.get("color")
    if isinstance(color, int):
        r = (color >> 16) & 0xFF
        g = (color >> 8) & 0xFF
        b = color & 0xFF
        if (
            r >= _NEAR_WHITE_RGB_THRESHOLD
            and g >= _NEAR_WHITE_RGB_THRESHOLD
            and b >= _NEAR_WHITE_RGB_THRESHOLD
        ):
            return True
    return False


def _is_hidden_docx_run(run_el: ET.Element) -> bool:
    rpr = run_el.find(f"{_W}rPr")
    if rpr is None:
        return False
    val_attr = f"{_W}val"
    for tag in (f"{_W}vanish", f"{_W}webHidden"):
        el = rpr.find(tag)
        if el is not None and el.attrib.get(val_attr, "true").strip().lower() not in {"0", "false"}:
            return True
    color = rpr.find(f"{_W}color")
    if color is not None:
        hex_val = color.attrib.get(val_attr, "").strip().lstrip("#")
        if len(hex_val) == 6:
            try:
                r = int(hex_val[0:2], 16)
                g = int(hex_val[2:4], 16)
                b = int(hex_val[4:6], 16)
                if (
                    r >= _NEAR_WHITE_RGB_THRESHOLD
                    and g >= _NEAR_WHITE_RGB_THRESHOLD
                    and b >= _NEAR_WHITE_RGB_THRESHOLD
                ):
                    return True
            except ValueError:
                pass
    sz = rpr.find(f"{_W}sz")
    if sz is not None:
        try:
            if int(sz.attrib.get(val_attr, "20")) <= _MIN_VISIBLE_DOCX_HALF_PT:
                return True
        except ValueError:
            pass
    return False


def _parse_word_xml(xml_bytes: bytes):
    """Parse a Word XML part keeping its namespace prefixes and declarations.

    The result is written back and read by Pandoc, whose DOCX reader finds elements by
    the document's own prefixes (``w:p``). ElementTree renames them (``ns0:p``) and
    drops unused declarations that ``mc:Ignorable`` still names, after which Pandoc
    rejects every DOCX ("couldn't parse docx file"). lxml keeps both; entities are not
    resolved and nothing is fetched (no XXE, no entity expansion).
    """
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    return etree, etree.fromstring(xml_bytes, parser)


def sanitize_docx_xml_bytes(xml_bytes: bytes) -> tuple[bytes, int]:
    """Remove hidden OOXML runs and invisible smuggling characters from a Word XML part.

    Returns the original bytes untouched when there is nothing to remove.
    """
    etree, root = _parse_word_xml(xml_bytes)

    removed_runs = 0
    for parent in list(root.iter()):
        to_remove = [child for child in list(parent) if child.tag == f"{_W}r" and _is_hidden_docx_run(child)]
        for child in to_remove:
            parent.remove(child)
            removed_runs += 1

    cleaned_chars = 0
    for text_el in root.iter(f"{_W}t"):
        if text_el.text:
            cleaned, count = strip_invisible_unicode(text_el.text)
            if count:
                text_el.text = cleaned
                cleaned_chars += count

    if not removed_runs and not cleaned_chars:
        return xml_bytes, 0
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True), removed_runs


def create_sanitized_docx_copy(source_path: Path) -> tuple[Path, int]:
    """Write a temporary DOCX with hidden runs stripped from body, header/footer,
    footnote/endnote and comment XML parts."""
    removed_total = 0
    with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(source_path, "r") as zin, zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "word/document.xml" or (
                    item.filename.startswith(
                        (
                            "word/header",
                            "word/footer",
                            "word/footnotes",
                            "word/endnotes",
                            "word/comments",
                        )
                    )
                    and item.filename.endswith(".xml")
                ):
                    try:
                        data, removed = sanitize_docx_xml_bytes(data)
                        removed_total += removed
                    except (ET.ParseError, ValueError, SyntaxError):
                        pass
                zout.writestr(item, data)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path, removed_total
