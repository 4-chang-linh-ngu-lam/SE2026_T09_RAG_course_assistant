"""Review item collection and JSONL export."""

from __future__ import annotations

import json
from pathlib import Path


def collect_review(pages: list[dict], page_quality: list[dict] | None = None) -> list[dict]:
    review = []
    holds_by_page = {
        item["page_id"]: item.get("hold_reasons") or {}
        for item in (page_quality or [])
        if isinstance(item, dict) and item.get("page_id") is not None
    }
    for page in pages:
        page_holds = holds_by_page.get(page.get("page_id"), {})
        for item in page.get("review", []):
            if item.get("block_id") is None:
                review.append(item)
        for block in page["blocks"]:
            block_type = block.get("block_type") or block.get("type")
            emitted_codes: set[str | None] = set()
            for flag in block.get("review_flags") or []:
                if flag.get("severity") in {"warning", "error"}:
                    emitted_codes.add(flag.get("code"))
                    review.append({
                        "page": page["page_id"],
                        "block_id": block["block_id"],
                        "block_type": block_type,
                        "bbox": block.get("bbox"),
                        "block_crop_path": block.get("block_crop_path"),
                        **flag,
                    })
            for hold_code in page_holds.get(block["block_id"]) or block.get("hold_reasons") or []:
                if hold_code not in emitted_codes:
                    emitted_codes.add(hold_code)
                    review.append({
                        "page": page["page_id"],
                        "block_id": block["block_id"],
                        "block_type": block_type,
                        "bbox": block.get("bbox"),
                        "block_crop_path": block.get("block_crop_path"),
                        "code": hold_code,
                        "severity": "warning",
                    })
    for item in page_quality or []:
        if not item.get("publish_authorized") and item.get("status") != "blank":
            review.append({
                "page": item["page_id"],
                "block_id": None,
                "block_type": "Page",
                "bbox": None,
                "code": "PUBLISH_NOT_AUTHORIZED",
                "severity": "warning",
                "reason": "source has no eligible recognition score or explicit trust",
            })
    return review


def write_review_queue(out_dir: Path, review_items: list[dict]) -> Path:
    target = Path(out_dir) / "review_queue.jsonl"
    content = "\n".join(json.dumps(item, ensure_ascii=False) for item in review_items)
    if content:
        content += "\n"
    target.write_text(content, encoding="utf-8")
    return target


