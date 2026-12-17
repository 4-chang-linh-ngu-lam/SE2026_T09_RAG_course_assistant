"""Reading order reconstruction for native, multi-column, and canonical blocks."""

from __future__ import annotations


def horizontal_overlap(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    overlap = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    return overlap / max(1e-9, min(a[2] - a[0], b[2] - b[0]))


def native_reading_order(entries: list[dict]) -> list[dict]:
    """Order entries top-to-bottom and left-to-right within aligned text rows."""
    def anchor(entry: dict) -> float:
        _, top, _, bottom = entry["bbox"]
        size = entry.get("size", 0)
        if entry.get("kind") == "text" and bottom - top <= 2.5 * size:
            return (top + bottom) / 2
        return top

    rows: list[list[dict]] = []
    for entry in sorted(entries, key=lambda item: (anchor(item), item["bbox"][0])):
        if rows:
            first = rows[-1][0]
            tolerance = 0.35 * min(first.get("size", 0), entry.get("size", 0))
            if (
                tolerance
                and anchor(entry) - anchor(first) <= tolerance
                and all(
                    entry["bbox"][0] >= other["bbox"][2] - tolerance
                    or entry["bbox"][2] <= other["bbox"][0] + tolerance
                    for other in rows[-1]
                )
            ):
                rows[-1].append(entry)
                continue
        rows.append([entry])
    return [entry for row in rows for entry in sorted(row, key=lambda item: item["bbox"][0])]


def column_reading_order(entries: list[dict], page_width: float) -> list[dict]:
    """Order a clean two-column page left column then right column."""
    if len(entries) < 6 or page_width <= 0:
        return entries
    mid = page_width / 2
    gutter = max(4.0, page_width * 0.03)
    left, right = [], []
    for entry in entries:
        bbox = entry.get("bbox")
        if not bbox or len(bbox) < 4:
            return entries
        x1, x2 = float(bbox[0]), float(bbox[2])
        if x2 <= mid - gutter:
            left.append(entry)
        elif x1 >= mid + gutter:
            right.append(entry)
        else:
            return entries
    text_left = sum(1 for entry in left if entry.get("kind") == "text")
    text_right = sum(1 for entry in right if entry.get("kind") == "text")
    if text_left < 3 or text_right < 3:
        return entries
    return native_reading_order(left) + native_reading_order(right)


def _split_horizontal_bands(blocks: list[dict], page_width: float) -> list[tuple[bool, list[dict]]]:
    """Partition body blocks at full-width spanning elements and clean horizontal gaps."""
    if not blocks:
        return []
    ordered = sorted(blocks, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
    heights = sorted(max(1.0, float(b["bbox"][3]) - float(b["bbox"][1])) for b in ordered)
    med_h = heights[len(heights) // 2]
    med_h = max(10.0, min(24.0, med_h))
    min_gap = max(6.0, 0.45 * med_h)

    segments: list[tuple[bool, list[dict]]] = []
    current: list[dict] = []
    cur_max_y2: float | None = None

    def flush_current() -> None:
        nonlocal current, cur_max_y2
        if current:
            segments.append((False, current))
            current = []
        cur_max_y2 = None

    for blk in ordered:
        x1, y1, x2, y2 = (float(v) for v in blk["bbox"])
        is_spanning = (x2 - x1) >= 0.72 * page_width
        if is_spanning:
            flush_current()
            segments.append((True, [blk]))
            continue
        if current and cur_max_y2 is not None and (y1 - cur_max_y2) >= min_gap:
            flush_current()
        current.append(blk)
        cur_max_y2 = y2 if cur_max_y2 is None else max(cur_max_y2, y2)

    flush_current()
    return segments


def _find_band_gutter(band: list[dict], page_width: float) -> tuple[float, list[dict], list[dict]] | None:
    """Find a clean vertical gutter splitting ``band`` into overlapping left & right columns."""
    if len(band) < 2 or page_width <= 0:
        return None
    min_x, max_x = 0.25 * page_width, 0.78 * page_width
    min_gutter = max(4.0, page_width * 0.012)
    min_col_width = 0.05 * page_width

    intervals = sorted((float(b["bbox"][0]), float(b["bbox"][2])) for b in band)
    merged_end = intervals[0][1]
    candidates: list[float] = []
    for x1, x2 in intervals[1:]:
        if x1 - merged_end >= min_gutter:
            gx = (merged_end + x1) / 2.0
            if min_x <= gx <= max_x:
                candidates.append(gx)
        if x2 > merged_end:
            merged_end = x2

    best: tuple[int, int, float, list[dict], list[dict]] | None = None
    for gx in candidates:
        left, right = [], []
        straddles = False
        for blk in band:
            bx1, _, bx2, _ = (float(v) for v in blk["bbox"])
            if bx2 <= gx:
                left.append(blk)
            elif bx1 >= gx:
                right.append(blk)
            else:
                straddles = True
                break
        if straddles or not left or not right:
            continue
        if not any((float(b["bbox"][2]) - float(b["bbox"][0])) >= min_col_width for b in left):
            continue
        if not any((float(b["bbox"][2]) - float(b["bbox"][0])) >= min_col_width for b in right):
            continue
        overlap_pairs = 0
        for lb in left:
            ly1, ly2 = float(lb["bbox"][1]), float(lb["bbox"][3])
            for rb in right:
                if min(ly2, float(rb["bbox"][3])) - max(ly1, float(rb["bbox"][1])) > 10.0:
                    overlap_pairs += 1
        if overlap_pairs < 1:
            continue
        score = (overlap_pairs, min(len(left), len(right)), -abs(gx - 0.60 * page_width))
        if best is None or score > best[:3]:
            best = (*score, left, right)

    if best is None:
        return None
    return best[2], best[3], best[4]


def _order_asymmetric_body(body: list[dict], page_width: float) -> list[dict]:
    """Order asymmetric 2-column textbook bands left-column then right-column recursively."""
    if len(body) < 2 or page_width <= 0:
        return sorted(body, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
    out: list[dict] = []
    for is_spanning, seg in _split_horizontal_bands(body, page_width):
        if is_spanning or len(seg) < 2:
            out.extend(sorted(seg, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0]))))
            continue
        split = _find_band_gutter(seg, page_width)
        if split is None:
            out.extend(sorted(seg, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0]))))
            continue
        _, left, right = split
        out.extend(_order_asymmetric_body(left, page_width))
        out.extend(_order_asymmetric_body(right, page_width))
    return out


def order_page_blocks(blocks: list[dict], page_width: float) -> list[dict]:
    """Order rendered/OCR blocks respecting clean symmetric or asymmetric multi-column gutters."""
    with_box = [b for b in blocks if b.get("bbox") and len(b["bbox"]) == 4]
    without_box = [b for b in blocks if not b.get("bbox") or len(b["bbox"]) != 4]
    if len(with_box) < 6 or page_width <= 0:
        ordered = sorted(with_box, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0]))) + without_box
        for order, block in enumerate(ordered):
            block["order"] = order
        return ordered

    body = [
        b for b in with_box
        if b.get("block_type", b.get("type")) not in {"PageHeader", "PageFooter", "PageNumber"}
    ]
    headers = sorted(
        [b for b in with_box if b.get("block_type", b.get("type")) == "PageHeader"],
        key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])),
    )
    footers = sorted(
        [b for b in with_box if b.get("block_type", b.get("type")) in {"PageFooter", "PageNumber"}],
        key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])),
    )
    mid = page_width / 2.0
    gutter = max(4.0, page_width * 0.025)
    left, right = [], []
    clean_split = len(body) >= 6
    for b in body:
        x1, x2 = float(b["bbox"][0]), float(b["bbox"][2])
        if x2 <= mid - gutter:
            left.append(b)
        elif x1 >= mid + gutter:
            right.append(b)
        else:
            clean_split = False
            break
    if clean_split and len(left) >= 3 and len(right) >= 3:
        left_sorted = sorted(left, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
        right_sorted = sorted(right, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
        ordered = headers + left_sorted + right_sorted + footers + without_box
    else:
        ordered = headers + _order_asymmetric_body(body, page_width) + footers + without_box
    for order, block in enumerate(ordered):
        block["order"] = order
    return ordered


def insert_in_reading_order(blocks: list[dict], block: dict) -> int:
    """Insert ``block`` before the first block below it in the same column."""
    box = block["bbox"]
    for index, other in enumerate(blocks):
        a = other.get("bbox")
        if not a or len(a) != 4:
            continue
        if a[1] > box[1] and horizontal_overlap(a, box) >= 0.5:
            blocks.insert(index, block)
            return index
    blocks.append(block)
    return len(blocks) - 1


def sort_page_headers(blocks: list[dict], page_width: float) -> None:
    """Order two-column page headers left column then right column."""
    positions = [
        index for index, block in enumerate(blocks)
        if block.get("block_type") == "PageHeader" and block.get("bbox")
    ]
    if len(positions) < 4:
        return
    headers = [blocks[index] for index in positions]
    left, right = [], []
    for block in headers:
        bbox = block["bbox"]
        center = (float(bbox[0]) + float(bbox[2])) / 2
        (left if center < page_width * 0.5 else right).append(block)
    if len(left) < 2 or len(right) < 2:
        return
    ordered = (
        sorted(left, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
        + sorted(right, key=lambda b: (float(b["bbox"][1]), float(b["bbox"][0])))
    )
    for index, block in zip(positions, ordered):
        blocks[index] = block


