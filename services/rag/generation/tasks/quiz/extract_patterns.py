"""Batch pattern extractor for growing ``exam_patterns.json``.

Reads exam PDFs/text files from a local folder, extracts reusable structural
archetypes (NEVER storing verbatim question stems or copied numbers),
deduplicates against existing ``pattern_id``s, and appends new patterns.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)

_EXTRACT_SYSTEM = """Bạn là chuyên gia phân tích cấu trúc đề thi THPT Toán GDPT 2018.
Từ nội dung Phần II / Phần III của đề thi, hãy trích xuất các KHUÔN MẪU TƯ DUY ẨN (KHÔNG chép lại đề, KHÔNG giữ số liệu cụ thể hay đáp án).
Trả về duy nhất 1 mảng JSON bọc trong ```json ... ``` với các trường:
[
  {
    "pattern_id": "snake_case_unique_id",
    "item_type": "true_false_4" hoặc "short_answer",
    "role": "bridge" hoặc "discriminator",
    "topic_cluster": "ten_chu_de_ngan",
    "core_mechanism": "Mô tả cơ chế tư duy ẩn (1-2 câu)",
    "modeling_traps": ["bẫy đọc hiểu / đơn vị / ràng buộc"],
    "difficulty_driver": "Vì sao câu này phân loại tốt?",
    "natural_domains": ["bối cảnh thực tế phù hợp"]
  }
]"""


def load_pattern_bank(path: str | Path | None = None) -> list[dict[str, Any]]:
    bank_path = Path(path) if path else Path(__file__).with_name("exam_patterns.json")
    if not bank_path.exists():
        return []
    data = json.loads(bank_path.read_text(encoding="utf-8"))
    patterns = data.get("patterns") if isinstance(data, dict) else []
    return [p for p in patterns if isinstance(p, dict)]


def _parse_list(text: str) -> list[dict[str, Any]]:
    if not text:
        return []
    m = _JSON_BLOCK_RE.search(text)
    raw = m.group(1).strip() if m else text.strip()
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        obj = json.loads(raw[start : end + 1])
        return [x for x in obj if isinstance(x, dict)] if isinstance(obj, list) else []
    except json.JSONDecodeError:
        return []


def extract_patterns_from_text(
    exam_text: str,
    *,
    source_tag: str,
    generator: Any,
    existing_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Extract deduplicated structural archetypes from one exam text."""
    if not exam_text.strip() or generator is None:
        return []
    reply = generator.generate_text(
        [
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {"role": "user", "content": f"NGUỒN: {source_tag}\n\nNỘI DUNG ĐỀ:\n{exam_text[:12000]}"},
        ],
        max_new_tokens=3072,
        temperature=0.2,
        enable_thinking=False,
    )
    seen = set(existing_ids or ())
    out: list[dict[str, Any]] = []
    for item in _parse_list(reply):
        pid = str(item.get("pattern_id") or "").strip()
        if not pid or pid in seen or not item.get("core_mechanism"):
            continue
        item["source_tag"] = source_tag
        seen.add(pid)
        out.append(item)
    return out
