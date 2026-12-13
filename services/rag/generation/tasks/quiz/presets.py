"""THPT 2025 exam framework presets and blueprint row helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PresetSectionSpec:
    section_key: str
    title: str
    item_type: str
    count: int
    points_per_item: float
    answer_format: str | None = None
    shuffle_items: bool = True
    shuffle_options: bool = True


@dataclass(frozen=True)
class ThptPreset:
    id: str
    label: str
    description: str
    duration_minutes: int
    exam_format: str
    scoring_rules: dict[str, Any]
    sections: tuple[PresetSectionSpec, ...]

    @property
    def total_items(self) -> int:
        return sum(sec.count for sec in self.sections)

    @property
    def total_points(self) -> float:
        return round(sum(sec.count * sec.points_per_item for sec in self.sections), 2)


_PART_1_TITLE = "PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn."
_PART_2_TITLE = "PHẦN II. Câu trắc nghiệm đúng sai."
_PART_3_TITLE = "PHẦN III. Câu trắc nghiệm trả lời ngắn."
_PART_4_TITLE = "PHẦN IV. Tự luận."

THPT_PRESETS: dict[str, ThptPreset] = {
    "thpt_2025_toan": ThptPreset(
        id="thpt_2025_toan",
        label="Toán THPT 2025 (22 câu · 90 phút)",
        description="12 câu chọn 1 đáp án (0.25đ) + 4 câu Đúng/Sai lũy tiến (4.0đ) + 6 câu Trả lời ngắn 4 ký tự (0.5đ).",
        duration_minutes=90,
        exam_format="THPT_2025",
        scoring_rules={"true_false_mode": "tiered_2025"},
        sections=(
            PresetSectionSpec("PART_1", _PART_1_TITLE, "single_choice", 12, 0.25),
            PresetSectionSpec("PART_2", _PART_2_TITLE, "true_false_4", 4, 1.0, shuffle_options=False),
            PresetSectionSpec(
                "PART_3",
                _PART_3_TITLE,
                "short_answer",
                6,
                0.5,
                answer_format="thpt_4char_numeric",
                shuffle_options=False,
            ),
        ),
    ),
    "thpt_2025_khtn": ThptPreset(
        id="thpt_2025_khtn",
        label="KHTN THPT 2025 — Lý / Hóa / Sinh / Tin (28 câu · 50 phút)",
        description="18 câu chọn 1 đáp án (0.25đ) + 4 câu Đúng/Sai lũy tiến (4.0đ) + 6 câu Trả lời ngắn 4 ký tự (0.25đ).",
        duration_minutes=50,
        exam_format="THPT_2025",
        scoring_rules={"true_false_mode": "tiered_2025"},
        sections=(
            PresetSectionSpec("PART_1", _PART_1_TITLE, "single_choice", 18, 0.25),
            PresetSectionSpec("PART_2", _PART_2_TITLE, "true_false_4", 4, 1.0, shuffle_options=False),
            PresetSectionSpec(
                "PART_3",
                _PART_3_TITLE,
                "short_answer",
                6,
                0.25,
                answer_format="thpt_4char_numeric",
                shuffle_options=False,
            ),
        ),
    ),
    "thpt_2025_khxh": ThptPreset(
        id="thpt_2025_khxh",
        label="KHXH THPT 2025 — Sử / Địa / GDKTPL (28 câu · 50 phút)",
        description="24 câu chọn 1 đáp án (0.25đ) + 4 câu Đúng/Sai lũy tiến (4.0đ).",
        duration_minutes=50,
        exam_format="THPT_2025",
        scoring_rules={"true_false_mode": "tiered_2025"},
        sections=(
            PresetSectionSpec("PART_1", _PART_1_TITLE, "single_choice", 24, 0.25),
            PresetSectionSpec("PART_2", _PART_2_TITLE, "true_false_4", 4, 1.0, shuffle_options=False),
        ),
    ),
    "hybrid_70_30": ThptPreset(
        id="hybrid_70_30",
        label="Kiểm tra Giữa kỳ / Cuối kỳ 70-30 (24 câu · 45 phút)",
        description="7.0đ trắc nghiệm (16 câu P.I + 2 câu P.II + 4 câu P.III) + 3.0đ Tự luận (2 câu P.IV).",
        duration_minutes=45,
        exam_format="HYBRID",
        scoring_rules={"true_false_mode": "tiered_2025"},
        sections=(
            PresetSectionSpec("PART_1", _PART_1_TITLE, "single_choice", 16, 0.25),
            PresetSectionSpec("PART_2", _PART_2_TITLE, "true_false_4", 2, 1.0, shuffle_options=False),
            PresetSectionSpec(
                "PART_3",
                _PART_3_TITLE,
                "short_answer",
                4,
                0.25,
                answer_format="thpt_4char_numeric",
                shuffle_options=False,
            ),
            PresetSectionSpec(
                "PART_4",
                _PART_4_TITLE,
                "short_essay",
                2,
                1.5,
                shuffle_items=False,
                shuffle_options=False,
            ),
        ),
    ),
}

_DEFAULT_LEVEL_CYCLE = ("biet", "hieu", "van_dung")


def default_section_key(item_type: str) -> str:
    if item_type in ("true_false_4", "true_false"):
        return "PART_2"
    if item_type == "short_answer":
        return "PART_3"
    if item_type == "short_essay":
        return "PART_4"
    return "PART_1"


def get_preset(preset_id: str) -> ThptPreset:
    if preset_id not in THPT_PRESETS:
        raise ValueError(f"unknown_preset:{preset_id}")
    return THPT_PRESETS[preset_id]


def serialize_preset(preset: ThptPreset) -> dict[str, Any]:
    return {
        "id": preset.id,
        "label": preset.label,
        "description": preset.description,
        "duration_minutes": preset.duration_minutes,
        "exam_format": preset.exam_format,
        "scoring_rules": dict(preset.scoring_rules),
        "total_items": preset.total_items,
        "total_points": preset.total_points,
        "sections": [
            {
                "section_key": s.section_key,
                "title": s.title,
                "item_type": "true_false" if s.item_type == "true_false_4" else s.item_type,
                "ai_item_type": s.item_type,
                "count": s.count,
                "points_per_item": s.points_per_item,
                "answer_format": s.answer_format,
                "shuffle_items": s.shuffle_items,
                "shuffle_options": s.shuffle_options,
            }
            for s in preset.sections
        ],
    }


def list_presets() -> list[dict[str, Any]]:
    return [serialize_preset(p) for p in THPT_PRESETS.values()]


_EXERCISE_ELIGIBLE_TYPES = frozenset({"single_choice", "short_answer", "short_essay"})
# Levels whose items an exercise-backed content mode draws from the book's exercises.
_EXERCISE_LEVELS = {"theory": frozenset(), "mixed": frozenset({"van_dung"}),
                    "exercise": frozenset({"hieu", "van_dung"})}


def build_matrix_from_preset(
    preset_id: str,
    sections: list[str | list[str]],
    *,
    source: str = "theory",
    exercise_sections: set[int] | frozenset[int] | None = None,
) -> list[dict[str, Any]]:
    """Distribute a preset's parts across sections and cognitive levels.

    Every part cycles Biết → Hiểu → Vận dụng item by item (continuing across
    sections), so each part carries all levels instead of one level per part.
    ``source`` is the content mode: ``theory`` keeps every row on lesson
    facts; ``mixed`` takes the Vận dụng items of exercise-eligible parts
    from the book's exercises; ``exercise`` also takes the Hiểu items. Biết
    items and true/false parts always stay on theory. Exercise rows are
    labelled Vận dụng (a variant problem is an application task).
    ``exercise_sections``: indexes of ``sections`` that contain exercises;
    ``None`` means all. Other sections keep those items on theory.
    The result is a starting point the teacher edits.
    """
    if not sections:
        raise ValueError("sections_required")
    if source not in _EXERCISE_LEVELS:
        raise ValueError("invalid_source")
    preset = get_preset(preset_id)
    rows: list[dict[str, Any]] = []
    sec_count = len(sections)
    remainder_offset = 0
    for part in preset.sections:
        base, rem = divmod(part.count, sec_count)
        level_cursor = 0
        for idx, sec in enumerate(sections):
            # Rotate which sections receive the remainder so the first one is not always favoured.
            qty = base + (1 if (idx - remainder_offset) % sec_count < rem else 0)
            if qty <= 0:
                continue
            per_level = dict.fromkeys(_DEFAULT_LEVEL_CYCLE, 0)
            for _ in range(qty):
                per_level[_DEFAULT_LEVEL_CYCLE[level_cursor % len(_DEFAULT_LEVEL_CYCLE)]] += 1
                level_cursor += 1
            exercise_count = 0
            if (part.item_type in _EXERCISE_ELIGIBLE_TYPES
                    and (exercise_sections is None or idx in exercise_sections)):
                for level in _EXERCISE_LEVELS[source]:
                    exercise_count += per_level[level]
                    per_level[level] = 0
            cells = [(level, count, "theory") for level, count in per_level.items()]
            cells.append(("van_dung", exercise_count, "exercise"))
            for level, count, row_source in cells:
                if count <= 0:
                    continue
                entry: dict[str, Any] = {
                    "section": sec,
                    "section_key": part.section_key,
                    "type": part.item_type,
                    "level": level,
                    "count": count,
                    "source": row_source,
                    "points": part.points_per_item,
                }
                if part.answer_format:
                    entry["answer_format"] = part.answer_format
                rows.append(entry)
        remainder_offset = (remainder_offset + rem) % sec_count
    return rows
