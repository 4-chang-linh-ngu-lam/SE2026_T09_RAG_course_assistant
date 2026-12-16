"""Level 0 native DOCX backend using Pandoc AST (OMML -> LaTeX, tables, media)."""

from __future__ import annotations

import html
import json
import os
import posixpath
import re
import subprocess
import zipfile
from contextvars import ContextVar
from pathlib import Path

from idp.backends.native.pdf import make_block, make_page
from idp.backends.native.text_sanitize import create_sanitized_docx_copy

# --- Pictures that are not figures ---------------------------------------------------------
# A MathType / Equation Editor formula is an OLE object; Pandoc only sees its preview picture
# (WMF/EMF/PNG), so the formula used to vanish from the sentence and come back as a "figure".
# The OLE ProgID says for certain what the picture is. A picture shorter than a text line
# placed inside a sentence is a symbol or a pasted formula, never a figure either.
_OLE_FORMULA_PROGID = re.compile(r"^Equation\.", re.I)
_RELATIONSHIP = re.compile(r'<Relationship\b(?=[^>]*\bId="(?P<id>[^"]+)")(?=[^>]*\bTarget="(?P<target>[^"]+)")')
INLINE_PICTURE_MAX_HEIGHT_IN = 0.4
UNAVAILABLE_FORMULA = "\u27e6Phần tài liệu chưa dùng được: công thức\u27e7"
UNAVAILABLE_SYMBOL = "\u27e6Phần tài liệu chưa dùng được: ký hiệu dạng ảnh\u27e7"
FORMULA_IMAGE_CODE = "FORMULA_IMAGE_NOT_READ"
INLINE_PICTURE_CODE = "INLINE_PICTURE_NOT_READ"
_FORMULA_MEDIA: ContextVar[frozenset[str]] = ContextVar("docx_formula_media", default=frozenset())


def _ole_objects(xml: str):
    """Each ``<w:object ...>...</w:object>`` element, in one linear pass.

    A lazy ``<w:object\\b.*?</w:object>`` regex rescans to the end of the part for
    every unclosed opening tag, which a crafted document can make quadratic.
    """
    open_tag, close_tag = "<w:object", "</w:object>"
    pos = 0
    while (start := xml.find(open_tag, pos)) >= 0:
        after = xml[start + len(open_tag) : start + len(open_tag) + 1]
        if after and (after.isalnum() or after in "_-.:"):
            pos = start + 1  # another tag, e.g. <w:objectEmbed>
            continue
        end = xml.find(close_tag, start)
        if end < 0:
            return
        pos = end + len(close_tag)
        yield xml[start:pos]


def ole_formula_media(path: Path) -> frozenset[str]:
    """File names (``image3.wmf``) of the preview pictures of OLE equation objects."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            parts = [n for n in names if re.fullmatch(r"word/(document|footnotes|endnotes)\.xml", n)]
            out: set[str] = set()
            for part in parts:
                xml = z.read(part).decode("utf-8", "replace")
                rels_name = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
                if rels_name not in names:
                    continue
                rels_xml = z.read(rels_name).decode("utf-8", "replace")
                targets = {
                    m.group("id"): m.group("target")
                    for m in _RELATIONSHIP.finditer(rels_xml)
                }
                for body in _ole_objects(xml):
                    progid = re.search(r'\bProgID="([^"]*)"', body)
                    if not progid or not _OLE_FORMULA_PROGID.match(progid.group(1)):
                        continue
                    for rid in re.findall(r'<v:imagedata\b[^>]*\br:id="([^"]+)"', body):
                        if rid in targets:
                            out.add(posixpath.basename(targets[rid]))
            return frozenset(out)
    except (OSError, zipfile.BadZipFile, KeyError):
        return frozenset()


def _length_in(value: str) -> float | None:
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(in|cm|mm|pt|px)?\s*", value or "")
    if not m:
        return None
    number, unit = float(m.group(1)), m.group(2) or "px"
    return number / {"in": 1.0, "cm": 2.54, "mm": 25.4, "pt": 72.0, "px": 96.0}[unit]


def picture_role(node: dict) -> str | None:
    """``formula`` (OLE equation preview), ``inline`` (shorter than a line), or None (a figure)."""
    try:
        attrs = dict(node["c"][0][2])
        target = str(node["c"][2][0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    name = posixpath.basename(target.replace("\\", "/"))
    if name and name in _FORMULA_MEDIA.get():
        return "formula"
    height = _length_in(attrs.get("height", ""))
    if height is not None and height <= INLINE_PICTURE_MAX_HEIGHT_IN:
        return "inline"
    return None


def _picture_marker(role: str) -> str:
    return UNAVAILABLE_FORMULA if role == "formula" else UNAVAILABLE_SYMBOL


def _pandoc_json_file(path: Path, assets: Path):
    try:
        import pypandoc
    except ImportError as exc:
        raise RuntimeError(
            "DOCX requires pypandoc/pandoc (`pip install pypandoc_binary` or system pandoc)."
        ) from exc
    assets.mkdir(parents=True, exist_ok=True)
    # Run pandoc directly with a deadline: a pathological DOCX must not hang the
    # worker past its lease (pypandoc has no timeout).
    try:
        proc = subprocess.run(
            [
                pypandoc.get_pandoc_path(),
                str(path),
                "--from=docx",
                "--to=json",
                f"--extract-media={assets}",
            ],
            capture_output=True,
            timeout=_pandoc_timeout_seconds(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("DOCX conversion timed out") from None
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise RuntimeError(f"DOCX conversion failed: {detail}")
    return json.loads(proc.stdout.decode("utf-8"))


def _pandoc_timeout_seconds() -> float:
    try:
        value = float(os.environ.get("IDP_PANDOC_TIMEOUT_SECONDS", "180"))
    except ValueError:
        value = 180.0
    return min(max(value, 10.0), 3600.0)


def pandoc_json_text(text: str):
    try:
        import pypandoc
    except ImportError:
        return None
    try:
        return json.loads(
            pypandoc.convert_text(
                text,
                "json",
                format="markdown+pipe_tables+tex_math_dollars",
            )
        )
    except Exception:
        return None


def _asset_path(assets: Path, target: str) -> Path | None:
    if not target:
        return None
    assets_root = assets.resolve()
    candidate = Path(target)
    candidates = [
        assets / target,
        assets / candidate.name,
        assets / "media" / candidate.name,
    ]
    for p in candidates:
        try:
            resolved = p.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and resolved.is_relative_to(assets_root):
            return resolved
    return None


def _inlines_text(inlines) -> str:
    out = []
    for node in inlines or []:
        t = node.get("t")
        c = node.get("c")
        if t == "Str":
            out.append(str(c))
        elif t == "Space":
            out.append(" ")
        elif t in {"SoftBreak", "LineBreak"}:
            out.append("\n" if t == "LineBreak" else " ")
        elif t in {"Emph", "Strong", "Underline", "Strikeout", "Superscript", "Subscript", "SmallCaps", "Quoted"}:
            out.append(_inlines_text(c[1] if t == "Quoted" else c))
        elif t == "Span":
            if isinstance(c, list) and len(c) > 1:
                out.append(_inlines_text(c[1]))
        elif t == "Code":
            out.append(str(c[1]) if isinstance(c, list) and len(c) > 1 else str(c))
        elif t == "Math":
            out.append("$" + str(c[1]) + "$")
        elif t == "Image" and (role := picture_role(node)):
            out.append(_picture_marker(role))
        elif t in {"Link", "Image"}:
            out.append(_inlines_text(c[1]))
        elif t == "Note":
            out.append(_blocks_text(c))
    return "".join(out)


def _inlines_md(inlines, assets: Path, latex: list, images: list) -> str:
    out = []
    for node in inlines or []:
        t = node.get("t")
        c = node.get("c")
        if t == "Str":
            out.append(str(c))
        elif t == "Space":
            out.append(" ")
        elif t == "SoftBreak":
            out.append(" ")
        elif t == "LineBreak":
            out.append("\n")
        elif t == "Emph":
            out.append("*" + _inlines_md(c, assets, latex, images) + "*")
        elif t == "Strong":
            out.append("**" + _inlines_md(c, assets, latex, images) + "**")
        elif t == "Underline":
            out.append(_inlines_md(c, assets, latex, images))
        elif t == "Span":
            if isinstance(c, list) and len(c) > 1:
                out.append(_inlines_md(c[1], assets, latex, images))
        elif t == "Strikeout":
            out.append("~~" + _inlines_md(c, assets, latex, images) + "~~")
        elif t == "Superscript":
            out.append("^" + _inlines_md(c, assets, latex, images) + "^")
        elif t == "Subscript":
            out.append("~" + _inlines_md(c, assets, latex, images) + "~")
        elif t == "Code":
            out.append("`" + str(c[1]) + "`")
        elif t == "Math":
            tex = str(c[1])
            latex.append(tex)
            out.append(("$$" + tex + "$$") if c[0].get("t") == "DisplayMath" else ("$" + tex + "$"))
        elif t == "Link":
            out.append("[" + _inlines_md(c[1], assets, latex, images) + "](" + str(c[2][0]) + ")")
        elif t == "Image":
            target = str(c[2][0])
            asset = _asset_path(assets, target)
            role = picture_role(node)
            if asset:
                images.append((str(asset), _inlines_text(c[1]), role))
            if role:
                out.append(_picture_marker(role))
            else:
                out.append("![" + _inlines_text(c[1]) + "](" + target + ")")
        elif t == "Quoted":
            out.append("“" + _inlines_md(c[1], assets, latex, images) + "”")
        elif t == "Note":
            out.append(_blocks_md(c, assets, latex, images))
    return "".join(out)


def _figure_parts(c) -> tuple[list, list]:
    """Unpack Pandoc 3.x Figure [attr, [short_caption, cap_blocks], body_blocks] safely."""
    if not isinstance(c, list):
        return [], []
    cap_raw = c[1] if len(c) > 1 else []
    body_raw = c[2] if len(c) > 2 else []
    cap_blocks: list = []
    if isinstance(cap_raw, list):
        if (
            len(cap_raw) == 2
            and isinstance(cap_raw[1], list)
            and (cap_raw[0] is None or isinstance(cap_raw[0], list))
        ):
            cap_blocks = [b for b in cap_raw[1] if isinstance(b, dict)]
            if not cap_blocks and isinstance(cap_raw[0], list):
                cap_blocks = [{"t": "Plain", "c": cap_raw[0]}]
        else:
            cap_blocks = [b for b in cap_raw if isinstance(b, dict)]
    body_blocks = [b for b in body_raw if isinstance(b, dict)] if isinstance(body_raw, list) else []
    return cap_blocks, body_blocks


def _blocks_text(blocks) -> str:
    out = []
    for b in blocks or []:
        t = b.get("t")
        c = b.get("c")
        if t in {"Para", "Plain"}:
            out.append(_inlines_text(c))
        elif t == "Header":
            out.append(_inlines_text(c[2]))
        elif t == "CodeBlock":
            out.append(str(c[1]))
        elif t == "BlockQuote":
            out.append(_blocks_text(c))
        elif t == "Div":
            if isinstance(c, list) and len(c) > 1:
                out.append(_blocks_text(c[1]))
        elif t == "Table":
            out.append(_table_text(c))
        elif t in {"BulletList", "OrderedList"}:
            items = c[1] if t == "OrderedList" else c
            out.append("\n".join(_blocks_text(x) for x in items))
        elif t == "Figure":
            cap_blocks, body_blocks = _figure_parts(c)
            out.append(_blocks_text(cap_blocks) + "\n" + _blocks_text(body_blocks))
    return "\n".join(x for x in out if x.strip())


def _blocks_md(blocks, assets: Path, latex: list, images: list) -> str:
    out = []
    for b in blocks or []:
        t = b.get("t")
        c = b.get("c")
        if t in {"Para", "Plain"}:
            out.append(_inlines_md(c, assets, latex, images))
        elif t == "Header":
            out.append("#" * min(6, int(c[0])) + " " + _inlines_md(c[2], assets, latex, images))
        elif t == "CodeBlock":
            out.append("```\n" + str(c[1]) + "\n```")
        elif t == "BlockQuote":
            out.append("> " + _blocks_md(c, assets, latex, images).replace("\n", "\n> "))
        elif t == "Div":
            if isinstance(c, list) and len(c) > 1:
                out.append(_blocks_md(c[1], assets, latex, images))
        elif t == "Table":
            out.append(_table_html(c, assets, latex, images))
        elif t in {"BulletList", "OrderedList"}:
            items = c[1] if t == "OrderedList" else c
            for idx, item in enumerate(items, 1):
                prefix = f"{idx}. " if t == "OrderedList" else "- "
                out.append(prefix + _blocks_md(item, assets, latex, images).replace("\n", "\n  "))
        elif t == "Figure":
            cap_blocks, body_blocks = _figure_parts(c)
            cap = _blocks_md(cap_blocks, assets, latex, images)
            body = _blocks_md(body_blocks, assets, latex, images)
            out.append((cap + "\n" + body).strip())
    return "\n\n".join(x for x in out if x.strip())


def _table_text(tbl) -> str:
    _, caption, _, head, bodies, foot = tbl
    rows = []
    if head and head[1]:
        rows.extend(head[1])
    for body in bodies or []:
        rows.extend(body[3])
    if foot and foot[1]:
        rows.extend(foot[1])
    text_rows = []
    for row in rows:
        cells = [_blocks_text(cell[4]) for cell in row[1]]
        text_rows.append(" | ".join(cells))
    cap = _blocks_text(caption[1]) if caption and len(caption) > 1 else ""
    return (cap + "\n" + "\n".join(text_rows)).strip()


def _table_html(tbl, assets: Path, latex: list, images: list) -> str:
    _, caption, _colspecs, head, bodies, foot = tbl
    rows = []
    if head and head[1]:
        rows.append(("head", head[1]))
    for body in bodies or []:
        if body[2]:
            rows.append(("head", body[2]))
        rows.append(("body", body[3]))
    if foot and foot[1]:
        rows.append(("body", foot[1]))

    out = ["<table>"]
    cap = _blocks_text(caption[1]) if caption and len(caption) > 1 else ""
    if cap:
        out.append(f"<caption>{html.escape(cap)}</caption>")
    for section, section_rows in rows:
        if section == "head":
            out.append("<thead>")
        elif section == "body" and (not out or out[-1] != "<tbody>"):
            out.append("<tbody>")
        for row in section_rows:
            out.append("<tr>")
            for cell in row[1]:
                _, align, rowspan, colspan, cell_blocks = cell
                tag = "th" if section == "head" else "td"
                attrs = []
                if align and align.get("t") == "AlignCenter":
                    attrs.append('style="text-align:center"')
                if align and align.get("t") == "AlignRight":
                    attrs.append('style="text-align:right"')
                if int(rowspan) > 1:
                    attrs.append(f'rowspan="{int(rowspan)}"')
                if int(colspan) > 1:
                    attrs.append(f'colspan="{int(colspan)}"')
                _blocks_md(cell_blocks, assets, latex, images)
                plain_cell = _blocks_text(cell_blocks)
                cell_html = html.escape(plain_cell).replace("\n", "<br/>")
                attr_str = f" {' '.join(attrs)}" if attrs else ""
                out.append(f"<{tag}{attr_str}>{cell_html}</{tag}>")
            out.append("</tr>")
        out.append("</thead>" if section == "head" else "</tbody>")
    out.append("</table>")
    return "".join(out)


def _is_strong_para(inlines) -> bool:
    meaningful = [
        x for x in (inlines or [])
        if x.get("t") not in {"Space", "SoftBreak", "LineBreak"}
    ]
    return bool(meaningful) and all(x.get("t") == "Strong" for x in meaningful)


def ast_to_blocks(ast_blocks, assets: Path) -> list[dict]:
    blocks: list[dict] = []
    section_stack: list[tuple[int, str]] = []
    section_path: list[str] = []

    def add(block_type, text="", markdown=None, latex=None, images=None, flags=None, bbox=None):
        block = make_block(
            f"b{len(blocks):04d}",
            block_type,
            bbox,
            text,
            markdown if markdown is not None else text,
            latex=latex or [],
            asset_paths=images or [],
            section_path=list(section_path),
            review_flags=flags or [],
        )
        block["order"] = len(blocks)
        blocks.append(block)

    def walk(nodes):
        for node in nodes or []:
            t = node.get("t")
            c = node.get("c")
            if t == "Header":
                level = int(c[0])
                text = _inlines_text(c[2])
                tex, imgs = [], []
                md = _inlines_md(c[2], assets, tex, imgs)
                while section_stack and section_stack[-1][0] >= level:
                    section_stack.pop()
                section_stack.append((level, text))
                section_path[:] = [x[1] for x in section_stack]
                add("SectionHeader", text, "#" * min(6, level) + " " + md, latex=tex, images=[x[0] for x in imgs])
            elif t in {"Para", "Plain"}:
                tex, imgs = [], []
                md = _inlines_md(c, assets, tex, imgs)
                text = _inlines_text(c)
                cap_heading = text.strip().isupper() and len(text.strip()) <= 90
                if (_is_strong_para(c) and len(text.strip()) <= 180) or cap_heading:
                    level = 2
                    while section_stack and section_stack[-1][0] >= level:
                        section_stack.pop()
                    section_stack.append((level, text.strip()))
                    section_path[:] = [x[1] for x in section_stack]
                    add("SectionHeader", text.strip(), "## " + md.strip(), latex=tex, images=[x[0] for x in imgs])
                    continue
                unread = [x for x in imgs if x[2]]
                remainder = text
                for marker in (UNAVAILABLE_FORMULA, UNAVAILABLE_SYMBOL):
                    remainder = remainder.replace(marker, "")
                if unread and not remainder.strip() and not any(x[2] == "formula" for x in unread):
                    pass  # a lone picture shorter than a line (bullet, icon): nothing to read
                elif text.strip():
                    # The marker stands where the unread formula is, so the sentence never
                    # silently loses it; QA reports it as a missing part. Info: not held.
                    add("Text", text, md, latex=tex, images=[x[0] for x in imgs], flags=[{
                        "block_id": f"b{len(blocks):04d}",
                        "code": FORMULA_IMAGE_CODE if any(x[2] == "formula" for x in unread) else INLINE_PICTURE_CODE,
                        "severity": "info",
                        "count": len(unread),
                    }] if unread else None)
                for asset, alt, role in imgs:
                    if role:
                        continue
                    flags = []
                    if not alt.strip():
                        flags.append({
                            "block_id": f"b{len(blocks):04d}",
                            "code": "FIGURE_CAPTION_REVIEW",
                            "severity": "warning",
                        })
                    add("Picture", alt, f"![{alt}]({Path(asset).as_posix()})", images=[asset], flags=flags)
            elif t == "Table":
                tex, imgs = [], []
                table_html = _table_html(c, assets, tex, imgs)
                table_text = _table_text(c)
                merged = "rowspan=" in table_html or "colspan=" in table_html
                flags = [{
                    "block_id": f"b{len(blocks):04d}",
                    "code": "TABLE_MERGED_CELLS",
                    "severity": "warning",
                }] if merged else []
                add("Table", table_text, table_html, latex=tex, images=[x[0] for x in imgs], flags=flags)
            elif t in {"BulletList", "OrderedList"}:
                items = c[1] if t == "OrderedList" else c
                text = "\n".join(_blocks_text(item) for item in items)
                tex, imgs = [], []
                md = _blocks_md([node], assets, tex, imgs)
                if text.strip():
                    add("Text", text, md, latex=tex, images=[x[0] for x in imgs])
            elif t == "Figure":
                cap_blocks, body_blocks = _figure_parts(c)
                cap = _blocks_text(cap_blocks)
                tex, imgs = [], []
                body_md = _blocks_md(body_blocks, assets, tex, imgs)
                body_text = _blocks_text(body_blocks)
                if imgs:
                    for asset, alt, _role in imgs:
                        caption_text = cap or alt
                        add(
                            "Picture",
                            caption_text,
                            f"![{caption_text}]({Path(asset).as_posix()})",
                            latex=tex,
                            images=[asset],
                            flags=[] if caption_text else [{
                                "block_id": f"b{len(blocks):04d}",
                                "code": "FIGURE_CAPTION_REVIEW",
                                "severity": "warning",
                            }],
                        )
                elif cap.strip() or body_text.strip():
                    combined_text = "\n".join(x for x in (cap, body_text) if x.strip())
                    combined_md = "\n\n".join(x for x in (cap, body_md) if x.strip())
                    add("Text", combined_text, combined_md, latex=tex)
            elif t == "Div":
                walk(c[1])
            elif t == "BlockQuote":
                text = _blocks_text(c)
                tex, imgs = [], []
                md = _blocks_md(c, assets, tex, imgs)
                if text.strip():
                    add("Text", text, "> " + md, latex=tex, images=[x[0] for x in imgs])
            elif t == "CodeBlock":
                text = str(c[1])
                add("Text", text, "```\n" + text + "\n```")

    walk(ast_blocks)
    return blocks


def docx_source_audit(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        xml = z.read("word/document.xml").decode("utf-8", "replace")
        app = z.read("docProps/app.xml").decode("utf-8", "replace") if "docProps/app.xml" in names else ""
    media = [n for n in names if n.startswith("word/media/")]
    equations = len(re.findall(r"<m:oMath(?:>|\s)", xml))
    tables = xml.count("<w:tbl>")
    textboxes = xml.count("<w:txbxContent")
    charts = sum(1 for n in names if n.startswith("word/charts/")) + xml.count("<c:chart")
    ole = xml.count("<o:OLEObject")
    # OLE equations (MathType, Equation Editor) are handled: their place in the text is
    # marked as an unread formula. Only other embedded objects are unsupported.
    ole_equations = len(re.findall(r'<o:OLEObject\b[^>]*\bProgID="Equation\.', xml, flags=re.I))
    smartart = sum(1 for n in names if n.startswith("word/diagrams/"))
    comments = "word/comments.xml" in names
    tracked = xml.count("<w:ins ") + xml.count("<w:del ")
    headers = [n for n in names if n.startswith("word/header")]
    footers = [n for n in names if n.startswith("word/footer")]
    m = re.search(r"<Pages>(\d+)</Pages>", app)
    unsupported = []
    for part_name, count in (
        ("textboxes", textboxes),
        ("charts", charts),
        ("ole_objects", ole - ole_equations),
        ("smartart", smartart),
        ("comments", 1 if comments else 0),
        ("tracked_changes", tracked),
    ):
        if count:
            unsupported.append({"part": part_name, "count": count})
    return {
        "tables": tables,
        "equations": equations,
        "media": len(media),
        "textboxes": textboxes,
        "charts": charts,
        "ole_objects": ole,
        "ole_equations": ole_equations,
        "smartart": smartart,
        "comments": comments,
        "tracked_changes": tracked,
        "headers": len(headers),
        "footers": len(footers),
        "declared_pages": int(m.group(1)) if m else None,
        "unsupported_parts": unsupported,
    }


def extract_docx_pages(path: Path, assets: Path) -> tuple[list[dict], dict]:
    sanitized_path, _removed_runs = create_sanitized_docx_copy(path)
    try:
        ast = _pandoc_json_file(sanitized_path, assets)
    finally:
        sanitized_path.unlink(missing_ok=True)
    token = _FORMULA_MEDIA.set(ole_formula_media(path))
    try:
        blocks = ast_to_blocks(ast.get("blocks", []), assets)
    finally:
        _FORMULA_MEDIA.reset(token)
    return [make_page(1, blocks, None, page_number=1)], docx_source_audit(path)
