"""Typed teacher configuration for the tutor (C6) and grade-band style (C4).

Teachers configure bounded fields, never a free-text system prompt, so their
settings cannot widen system policy or inject instructions. Defaults marked
PENDING follow the architecture's proposed defaults and still need the product
owner's decision (GD-02, GD-06); they are not business rules.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields

GUIDANCE_LEVELS = ("light", "balanced", "strong")


@dataclass(frozen=True)
class TutorConfig:
    allow_general_knowledge: bool = False   # PENDING GD-02: off unless the teacher enables it per class
    hint_reveal_after: int = 3              # PENDING GD-06: wrong checks on a step before its answer is shown
                                            # (only when allow_solution_reveal; otherwise answers stay hidden)
    allow_solution_reveal: bool = True      # may the student ask to see the full worked solution
    guidance_level: str = "balanced"        # how strongly step-by-step withholds answers
    max_answer_words: int = 130             # concise tutor QA length ceiling for <3s E2E latency

    def __post_init__(self):
        if (type(self.allow_general_knowledge) is not bool or type(self.allow_solution_reveal) is not bool
                or type(self.hint_reveal_after) is not int or not 1 <= self.hint_reveal_after <= 10
                or self.guidance_level not in GUIDANCE_LEVELS
                or type(self.max_answer_words) is not int or not 40 <= self.max_answer_words <= 300):
            raise ValueError("invalid_tutor_config")

    @classmethod
    def from_mapping(cls, data) -> TutorConfig:
        if data is None:
            return cls()
        if not isinstance(data, dict) or set(data) - {f.name for f in fields(cls)}:
            raise ValueError("invalid_tutor_config")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)


def as_config(value) -> TutorConfig:
    """Accept a TutorConfig, a plain mapping (as stored by the service) or None."""
    return value if isinstance(value, TutorConfig) else TutorConfig.from_mapping(value)


def grade_band(grade) -> str | None:
    if grade is None:
        return None
    if type(grade) is not int or not 6 <= grade <= 12:
        raise ValueError("grade must be 6..12")
    return "THCS" if grade <= 9 else "THPT"


def tutor_pronouns(grade) -> tuple[str, str]:
    """Return consistent ``(assistant, student)`` address pronouns by school grade band."""
    return ("Lumi", "em") if grade_band(grade) == "THCS" else ("mình", "bạn")


def sanitize_class_context(class_name: str | None = None, doc_titles=()) -> dict | None:
    """Bound untrusted class/document metadata for framing-only inclusion in user JSON payloads."""
    out: dict = {}
    if isinstance(class_name, str):
        clean_name = " ".join(class_name.split())[:80].strip()
        if clean_name:
            out["class_name"] = clean_name
    titles: list[str] = []
    seen: set[str] = set()
    for raw in doc_titles or ():
        if not isinstance(raw, str):
            continue
        clean_title = " ".join(raw.split())[:80].strip()
        if clean_title and clean_title.casefold() not in seen:
            seen.add(clean_title.casefold())
            titles.append(clean_title)
            if len(titles) >= 8:
                break
    if titles:
        out["documents"] = titles
    return out or None


def style_instruction(grade) -> str:
    band = grade_band(grade)
    if band == "THCS":
        return (f"Audience: Vietnamese lower-secondary students (grade {grade}). Use short sentences "
                "and plain words; explain a subject term the first time it is used.")
    if band == "THPT":
        return (f"Audience: Vietnamese upper-secondary students (grade {grade}). Be precise, use the "
                "subject's standard curriculum terminology, and stay concise.")
    return "Audience: Vietnamese secondary-school students (grades 6-12). Use clear, age-appropriate language."


GUIDANCE_TEXT = {
    "light": "Give a clear hint that names the idea or formula needed, but not the result.",
    "balanced": "Ask a guiding question or point to the relevant idea; do not state the step's result.",
    "strong": "Only ask a short guiding question; never name the result, formula value or final answer.",
}


def tutor_style_instruction(grade) -> str:
    band = grade_band(grade)
    if band == "THCS":
        return (
            f"Đối tượng: học sinh THCS (lớp {grade}). Dùng câu ngắn gọn, ngôn từ gần gũi, dễ hiểu; "
            "giải thích ngắn gọn thuật ngữ chuyên môn khi nhắc tới lần đầu. Xưng hô nhất quán 'Lumi – em'."
        )
    if band == "THPT":
        return (
            f"Đối tượng: học sinh THPT (lớp {grade}). Diễn đạt chính xác, chuẩn thuật ngữ chương trình "
            "phổ thông và trình bày súc tích, mạch lạc. Xưng hô nhất quán 'mình – bạn'."
        )
    return (
        "Đối tượng: học sinh phổ thông (lớp 6–12). Diễn đạt rõ ràng, chuẩn mực và phù hợp lứa tuổi. "
        "Xưng hô nhất quán 'mình – bạn'."
    )


GUIDANCE_TEXT_VI = {
    "light": "Đưa gợi ý rõ về hướng làm hoặc công thức cần dùng, tuyệt đối không nêu kết quả.",
    "balanced": "Đặt câu hỏi gợi mở hoặc chỉ ra ý liên quan trọng tâm; không nêu kết quả của bước.",
    "strong": "Chỉ đặt câu hỏi gợi mở thật ngắn gọn; không nêu giá trị, công thức thay sẵn hay đáp số.",
}
