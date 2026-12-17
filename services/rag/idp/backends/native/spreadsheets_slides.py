"""Level 0 native CSV, XLSX spreadsheet, and PPTX presentation backends."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from idp.backends.native.pdf import make_block, make_page
from idp.backends.native.text_formats import decode_txt
from idp.input.validation import InputError
from idp.processing.table import clean_table_rows, rows_to_html


_PPTX_IMAGE_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".wmf", ".emf", ".svg"}
)

def csv_pages(path: Path, assets: Path, profile: str) -> list[dict]:
    del assets, profile
    raw, _ = decode_txt(path)
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    rows = []
    flags = []
    for row in csv.reader(io.StringIO(raw), delimiter=delimiter):
        if len(rows) >= 2000:
            flags.append({"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "row limit 2000"})
            break
        rows.append([str(cell) for cell in row])
    if not rows:
        raise InputError("EMPTY_DOCUMENT", "CSV has no rows")
    width = max(len(row) for row in rows)
    if width > 100:
        flags.append({"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "column limit 100"})
        rows = [row[:100] for row in rows]
    table_html = rows_to_html(rows)
    table_text = " ".join(" ".join(row) for row in rows)
    block = make_block("p0001_b000", "Table", None, table_text, table_html, review_flags=flags, section_path=[path.stem])
    block["table_html"] = table_html
    return [make_page(1, [block], None, page_number=1)]


def xlsx_pages(path: Path, assets: Path, profile: str) -> list[dict]:
    del assets, profile
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("xlsx ingestion requires openpyxl (`pip install openpyxl`)") from exc
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    pages = []
    try:
        for sheet_index, sheet in enumerate(workbook.worksheets, 1):
            rows = []
            row_truncated = False
            col_truncated = False
            for values in sheet.iter_rows(values_only=True):
                if len(rows) >= 2000:
                    row_truncated = True
                    break
                row = ["" if value is None else str(value) for value in values[:100]]
                if len(values) > 100:
                    col_truncated = True
                rows.append(row)
            blocks = [make_block(f"p{sheet_index:04d}_b000", "SectionHeader", None, sheet.title, f"# {sheet.title}", section_path=[sheet.title])]
            table_html = rows_to_html(rows)
            if table_html:
                flags = []
                if row_truncated:
                    flags.append({"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "row limit 2000"})
                if col_truncated:
                    flags.append({"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "column limit 100"})
                cleaned_rows = clean_table_rows(rows)
                block = make_block(
                    f"p{sheet_index:04d}_b001", "Table", None,
                    " ".join(" ".join(row) for row in cleaned_rows), table_html,
                    review_flags=flags,
                    section_path=[sheet.title],
                )
                block["table_html"] = table_html
                blocks.append(block)
            else:
                blocks.append(
                    make_block(f"p{sheet_index:04d}_b001", "Text", None, "", "", review_flags=[{"code": "SHEET_EMPTY", "severity": "warning"}], section_path=[sheet.title])
                )
            pages.append(make_page(sheet_index, blocks, None, page_number=sheet_index))
    finally:
        workbook.close()
    if not pages:
        raise InputError("EMPTY_DOCUMENT", "workbook has no sheets")
    return pages


def _group_transform(shape, parent_transform: tuple[float, float, float, float] | None):
    """Compose OOXML group child transform into slide coordinate space when available."""
    xfrm = getattr(getattr(getattr(shape, "_element", None), "grpSpPr", None), "xfrm", None)
    if xfrm is None:
        return parent_transform
    off = getattr(xfrm, "off", None)
    ext = getattr(xfrm, "ext", None)
    ch_off = getattr(xfrm, "chOff", None)
    ch_ext = getattr(xfrm, "chExt", None)
    if off is None or ext is None or ch_off is None or ch_ext is None:
        return parent_transform
    gw, gh = float(getattr(ext, "cx", 0) or 0), float(getattr(ext, "cy", 0) or 0)
    cw, ch = float(getattr(ch_ext, "cx", 0) or 0), float(getattr(ch_ext, "cy", 0) or 0)
    if gw <= 0 or gh <= 0 or cw <= 0 or ch <= 0:
        return parent_transform
    gx, gy = float(getattr(off, "x", 0) or 0), float(getattr(off, "y", 0) or 0)
    cx, cy = float(getattr(ch_off, "x", 0) or 0), float(getattr(ch_off, "y", 0) or 0)
    if parent_transform is not None:
        pox, poy, psx, psy = parent_transform
        gx = pox + gx * psx
        gy = poy + gy * psy
        gw = gw * psx
        gh = gh * psy
    sx = gw / cw
    sy = gh / ch
    return (gx - cx * sx, gy - cy * sy, sx, sy)


def _shape_bbox(
    shape,
    slide_width: float,
    slide_height: float,
    *,
    parent_bbox: list[float] | None = None,
    transform: tuple[float, float, float, float] | None = None,
) -> list[float] | None:
    left, top, width, height = shape.left, shape.top, shape.width, shape.height
    if None in (left, top, width, height):
        raw_box = list(parent_bbox) if parent_bbox is not None else None
    else:
        x1, y1 = float(left), float(top)
        x2, y2 = x1 + float(width), y1 + float(height)
        if transform is not None:
            ox, oy, sx, sy = transform
            x1, y1 = ox + x1 * sx, oy + y1 * sy
            x2, y2 = ox + x2 * sx, oy + y2 * sy
        raw_box = [x1, y1, x2, y2]
    if raw_box is None:
        return None
    clamped = [
        max(0.0, min(slide_width, float(raw_box[0]))),
        max(0.0, min(slide_height, float(raw_box[1]))),
        max(0.0, min(slide_width, float(raw_box[2]))),
        max(0.0, min(slide_height, float(raw_box[3]))),
    ]
    if clamped[2] <= clamped[0] or clamped[3] <= clamped[1]:
        return None
    return clamped


MAX_CHART_CATEGORIES = 200
MAX_CHART_SERIES = 12


def _chart_number(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return str(value)


def _chart_title(chart) -> str:
    try:
        if chart.has_title and chart.chart_title.has_text_frame:
            return chart.chart_title.text_frame.text.strip()
    except (AttributeError, KeyError, ValueError):
        pass
    return ""


def _chart_rows(chart) -> tuple[list[list[str]], bool]:
    """Rows of a category or XY chart as stored in the file: exact values, nothing estimated."""
    plots = list(chart.plots)
    if not plots:
        return [], False
    truncated = False
    series_list = [(plot, series) for plot in plots for series in plot.series]
    if len(series_list) > MAX_CHART_SERIES:
        series_list, truncated = series_list[:MAX_CHART_SERIES], True
    if not series_list:
        return [], False
    names = [(series.name or f"Chuỗi {i}").strip() for i, (_, series) in enumerate(series_list, 1)]

    first_plot = series_list[0][0]
    xy_values = first_plot.__class__.__name__ == "XyPlot"
    if xy_values:
        x_nodes = series_list[0][1]._element.xpath("c:xVal//c:v")
        categories = [node.text or "" for node in x_nodes]
        axis_label = "x"
    else:
        categories = [str(label) for label in first_plot.categories]
        axis_label = ""
    if len(categories) > MAX_CHART_CATEGORIES:
        categories, truncated = categories[:MAX_CHART_CATEGORIES], True
    if not categories:
        return [], False

    columns = []
    for _, series in series_list:
        values = list(series.values)[: len(categories)]
        values += [None] * (len(categories) - len(values))
        columns.append([_chart_number(v) for v in values])
    rows = [[axis_label, *names]]
    for index, category in enumerate(categories):
        rows.append([category, *(column[index] for column in columns)])
    return rows, truncated


def _chart_blocks(shape, bbox, slide_index: int, offset: int, section: list[str]) -> list[dict]:
    """Native chart data as an exact table (after the chart's own title, if it has one).

    Only text stored in the file is emitted: the title verbatim as a ``Text`` block (not ``Caption``: an adjacent picture would take it as its caption), never
    the shape's internal name ("Chart 3") or a made-up label. ``[]`` when it cannot be read.
    """
    try:
        chart = shape.chart
        rows, truncated = _chart_rows(chart)
        title = _chart_title(chart)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return []
    cleaned = clean_table_rows(rows)
    if len(cleaned) < 2:
        return []
    table_html = rows_to_html(rows)
    flags = [{"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "chart size limit"}] if truncated else []
    out = []
    if title:
        out.append(make_block(
            f"p{slide_index:04d}_b{offset:03d}", "Text", bbox, title, title, section_path=section,
        ))
    table = make_block(
        f"p{slide_index:04d}_b{offset + len(out):03d}", "Table", bbox,
        " ".join(" ".join(row) for row in cleaned), table_html,
        review_flags=flags, section_path=section,
    )
    table["table_html"] = table_html
    out.append(table)
    return out


def pptx_pages(path: Path, assets: Path, profile: str) -> list[dict]:
    del profile
    try:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except ImportError as exc:
        raise RuntimeError("pptx ingestion requires python-pptx (`pip install python-pptx`)") from exc
    presentation = Presentation(path)
    pages = []
    slide_w = float(presentation.slide_width or 0)
    slide_h = float(presentation.slide_height or 0)
    slide_size = [slide_w, slide_h]
    for slide_index, slide in enumerate(presentation.slides, 1):
        blocks = []
        title_shape = slide.shapes.title

        def collect(shape, parent_bbox: list[float] | None = None, transform=None):
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                grp_bbox = _shape_bbox(
                    shape, slide_w, slide_h, parent_bbox=parent_bbox, transform=transform
                )
                child_transform = _group_transform(shape, transform)
                for child in shape.shapes:
                    collect(child, parent_bbox=grp_bbox, transform=child_transform)
                return
            bbox = _shape_bbox(
                shape, slide_w, slide_h, parent_bbox=parent_bbox, transform=transform
            )
            if bbox is None:
                return
            if shape.has_text_frame:
                text = "\n".join(p.text for p in shape.text_frame.paragraphs if p.text.strip()).strip()
                if text:
                    is_title = title_shape is not None and (
                        shape is title_shape
                        or (
                            getattr(shape, "shape_id", None) is not None
                            and shape.shape_id == getattr(title_shape, "shape_id", None)
                        )
                    )
                    blocks.append(make_block(
                        f"p{slide_index:04d}_b{len(blocks):03d}",
                        "SectionHeader" if is_title else "Text",
                        bbox, text, f"# {text}" if is_title else text,
                        section_path=[title_shape.text] if title_shape else [],
                    ))
            if shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                table_html = rows_to_html(rows)
                if table_html:
                    cleaned_rows = clean_table_rows(rows)
                    block = make_block(
                        f"p{slide_index:04d}_b{len(blocks):03d}", "Table", bbox,
                        " ".join(" ".join(row) for row in cleaned_rows), table_html,
                        section_path=[title_shape.text] if title_shape else [],
                    )
                    block["table_html"] = table_html
                    blocks.append(block)
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    image = shape.image
                    blob = image.blob
                    suffix = Path(image.filename or "image.png").suffix.lower()
                except (ValueError, KeyError, AttributeError) as error:
                    # A linked (not embedded) or broken picture: keep the slide, flag the loss.
                    bid = f"p{slide_index:04d}_b{len(blocks):03d}"
                    blocks.append(make_block(
                        bid, "Picture", bbox, shape.name, "",
                        section_path=[title_shape.text] if title_shape else [],
                        review_flags=[{
                            "block_id": bid,
                            "code": "IMAGE_EXTRACTION_FAILED",
                            "severity": "warning",
                            "error": type(error).__name__,
                        }],
                    ))
                    return
                if suffix not in _PPTX_IMAGE_SUFFIXES:
                    suffix = ".png"
                target = assets / f"pptx_{slide_index:03d}_{len(blocks):03d}{suffix}"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
                blocks.append(make_block(
                    f"p{slide_index:04d}_b{len(blocks):03d}",
                    "Picture", bbox, shape.name, f"![{shape.name}]({target.as_posix()})",
                    asset_paths=[str(target)], section_path=[title_shape.text] if title_shape else [],
                ))
            if shape.has_chart:
                section = [title_shape.text] if title_shape else []
                extracted = _chart_blocks(shape, bbox, slide_index, len(blocks), section)
                if extracted:
                    blocks.extend(extracted)
                else:
                    blocks.append(make_block(
                        f"p{slide_index:04d}_b{len(blocks):03d}",
                        "Text", bbox, f"[Chart: {shape.name}]", f"[Chart: {shape.name}]",
                        review_flags=[{"code": "CHART_NOT_EXTRACTED", "severity": "warning"}],
                        section_path=section,
                    ))

        for shape in slide.shapes:
            collect(shape)
        if not blocks:
            empty_bbox = [0.0, 0.0, slide_w, slide_h] if slide_w > 0 and slide_h > 0 else None
            blocks.append(make_block(
                f"p{slide_index:04d}_b000", "Text", empty_bbox, "", "",
                review_flags=[{"code": "SLIDE_EMPTY", "severity": "warning"}],
            ))
        pages.append(make_page(slide_index, blocks, slide_size, page_number=slide_index))
    if not pages:
        raise InputError("EMPTY_DOCUMENT", "presentation has no slides")
    return pages
