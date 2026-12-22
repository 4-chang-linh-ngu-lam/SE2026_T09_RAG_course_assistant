"""Flexible ExamProfile & LessonScope parsing from a teacher's natural prompt.

Supports:
- ``lesson_quiz``: light NB/TH end-of-lesson quiz strictly scoped to taught pages.
- ``topic_review``: compact single-topic test that STILL includes 1 VDC discriminator.
- ``thpt_mock``: balanced 22-question GDPT 2018 mock (2 VD / 2 high-VD / 2 VDC Breaker in Part III).
- Hybrid ``LessonScope``: ``page_ranges`` union ``extra_pages`` union ``extra_concepts``
  (handles teaching pages 1–10 plus scattered formulas from pages 11–20).
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any


def _fold(text: str) -> str:
    s = (text or "").lower().replace("đ", "d")
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


@dataclass(frozen=True)
class ExamProfile:
    preset: str = "thpt_mock"  # lesson_quiz | topic_review | thpt_mock | custom
    total_questions: int = 22
    nb: int = 8
    th: int = 6
    vd: int = 6
    vdc_breaker: int = 2
    single_topic: bool = False

    def summary_vi(self) -> str:
        parts = []
        if self.nb:
            parts.append(f"{self.nb} NB")
        if self.th:
            parts.append(f"{self.th} TH")
        if self.vd:
            parts.append(f"{self.vd} VD")
        if self.vdc_breaker:
            parts.append(f"{self.vdc_breaker} VDC")
        return f"{self.total_questions} câu ({', '.join(parts) or 'cân bằng'})"


PRESET_PROFILES: dict[str, ExamProfile] = {
    "lesson_quiz": ExamProfile("lesson_quiz", total_questions=8, nb=5, th=3, vd=0, vdc_breaker=0, single_topic=True),
    "topic_review": ExamProfile("topic_review", total_questions=12, nb=4, th=4, vd=3, vdc_breaker=1, single_topic=True),
    "thpt_mock": ExamProfile("thpt_mock", total_questions=22, nb=8, th=6, vd=6, vdc_breaker=2, single_topic=False),
}


@dataclass(frozen=True)
class LessonScope:
    document_id: str = ""
    page_ranges: tuple[tuple[int, int], ...] = ()
    extra_pages: tuple[int, ...] = ()
    extra_concepts: tuple[str, ...] = ()
    allow_out_of_order: bool = True

    def is_unrestricted(self) -> bool:
        return not self.page_ranges and not self.extra_pages and not self.extra_concepts

    def matches_chunk(self, chunk: dict[str, Any]) -> bool:
        """Fail-closed scope filter over a chunk dict with ``page_number``/``text``/``concepts``."""
        if self.document_id and str(chunk.get("document_id") or "") not in ("", self.document_id):
            return False
        if self.is_unrestricted():
            return True
        page_raw = chunk.get("page_number")
        try:
            page = int(page_raw) if page_raw is not None else None
        except (TypeError, ValueError):
            page = None
        if page is not None:
            for lo, hi in self.page_ranges:
                if lo <= page <= hi:
                    return True
            if page in self.extra_pages:
                return True
        if self.extra_concepts:
            blob = _fold(
                " ".join(
                    [
                        str(chunk.get("text") or ""),
                        str(chunk.get("heading") or ""),
                        " ".join(str(c) for c in (chunk.get("concepts") or [])),
                    ]
                )
            )
            for kw in self.extra_concepts:
                k = _fold(kw).strip()
                if len(k) >= 2 and k in blob:
                    return True
        return False

    def summary_vi(self) -> str:
        bits = []
        if self.page_ranges:
            bits.append("trang " + ", ".join(f"{lo}–{hi}" for lo, hi in self.page_ranges))
        if self.extra_pages:
            bits.append("trang lẻ " + ", ".join(str(p) for p in self.extra_pages))
        if self.extra_concepts:
            bits.append("bổ sung: " + ", ".join(self.extra_concepts))
        return " + ".join(bits) if bits else "toàn bộ tài liệu"


def _regex_parse_teacher_request(prompt: str, document_id: str = "") -> tuple[ExamProfile, LessonScope]:
    txt = prompt or ""
    low = _fold(txt)

    if any(k in low for k in ("quiz cuoi bai", "cuoi bai", "kiem tra bai cu")):
        base = PRESET_PROFILES["lesson_quiz"]
    elif any(k in low for k in ("on tap", "1 chu de", "mot chu de", "chuong")):
        base = PRESET_PROFILES["topic_review"]
    else:
        base = PRESET_PROFILES["thpt_mock"]

    # Optional explicit question count override (e.g. "10 câu")
    m_cnt = re.search(r"(\d{1,2})\s*c[aâ]u", txt, re.IGNORECASE)
    if m_cnt:
        n = max(1, min(40, int(m_cnt.group(1))))
        if base.preset == "lesson_quiz":
            nb = (n * 5 + 4) // 8
            profile = ExamProfile(base.preset, n, nb, max(0, n - nb), 0, 0, True)
        elif base.preset == "topic_review":
            vdc = 1 if n >= 6 else 0
            rem = n - vdc
            nb = rem // 3
            th = rem // 3
            vd = rem - nb - th
            profile = ExamProfile(base.preset, n, nb, th, vd, vdc, True)
        else:
            profile = ExamProfile(base.preset, n, max(0, n // 3), max(0, n // 4), max(0, n - n // 3 - n // 4 - 2), min(2, n), False)
    else:
        profile = base

    # Page ranges: "trang 1-10", "trang 1 đến 10"
    ranges: list[tuple[int, int]] = []
    for lo_s, hi_s in re.findall(r"trang\s+(\d+)\s*(?:[-–—]|đến|den|tới|toi)\s*(\d+)", txt, re.IGNORECASE):
        lo, hi = int(lo_s), int(hi_s)
        if 1 <= lo <= hi:
            ranges.append((lo, hi))

    # Extra single pages: "trang 14, 18"
    extra_pages: list[int] = []
    for m_ep in re.finditer(r"trang\s+(\d+)(?!\s*(?:[-–—]|đến|den|tới|toi|\d))", txt, re.IGNORECASE):
        p = int(m_ep.group(1))
        if p >= 1 and not any(lo <= p <= hi for lo, hi in ranges):
            extra_pages.append(p)

    # Extra concepts after "cộng thêm" / "thêm" / "kèm"
    extra_concepts: list[str] = []
    m_ex = re.search(r"(?:cộng thêm|thêm|kèm theo|kèm)\s+(?:kiến thức|công thức|mục|phần)?\s*([^\.;\n]+)", txt, re.IGNORECASE)
    if m_ex:
        raw_ex = re.sub(r"(?:ở|tại|trong)\s+(?:phần sau|cuối bài|trang\s+[\d,\s–\-]+).*$", "", m_ex.group(1), flags=re.IGNORECASE).strip()
        for piece in re.split(r"[,/]+|\s+và\s+", raw_ex):
            clean = piece.strip(" .")
            if len(clean) >= 2:
                extra_concepts.append(clean)

    scope = LessonScope(
        document_id=document_id,
        page_ranges=tuple(ranges),
        extra_pages=tuple(sorted(set(extra_pages))),
        extra_concepts=tuple(extra_concepts),
    )
    return profile, scope


def parse_teacher_request(
    prompt: str,
    *,
    document_id: str = "",
    generator: Any = None,
    available_headings: list[str] | None = None,
    timeout_s: float = 15.0,
) -> tuple[ExamProfile, LessonScope, str]:
    """Parse a teacher's natural Vietnamese prompt into ``(ExamProfile, LessonScope, confirmation_vi)``."""
    fallback_profile, fallback_scope = _regex_parse_teacher_request(prompt, document_id=document_id)
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        conf = f"Sẽ sinh {fallback_profile.summary_vi()} từ {fallback_scope.summary_vi()}."
        return fallback_profile, fallback_scope, conf

    headings_txt = "\n".join(f"- {h}" for h in (available_headings or [])[:40])
    sys_msg = (
        "Trích xuất cấu hình sinh đề từ câu yêu cầu giáo viên thành DUY NHẤT 1 JSON:\n"
        "{\n"
        '  "preset": "lesson_quiz" | "topic_review" | "thpt_mock" | "custom",\n'
        '  "total_questions": 8,\n'
        '  "nb": 5, "th": 3, "vd": 0, "vdc_breaker": 0,\n'
        '  "page_ranges": [[1, 10]],\n'
        '  "extra_pages": [],\n'
        '  "extra_concepts": ["tên công thức/mục bổ sung nếu có"]\n'
        "}\n"
        "Lưu ý: `topic_review` (ôn tập 1 chủ đề) mặc định vẫn giữ `vdc_breaker >= 1` nếu >= 6 câu; "
        "`lesson_quiz` (quiz cuối bài) mặc định chỉ NB/TH."
    )
    user_msg = f"YÊU CẦU: {prompt.strip()}" + (f"\n\nMỤC LỤC TÀI LIỆU:\n{headings_txt}" if headings_txt else "")
    try:
        raw = generator.generate_text(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
            max_new_tokens=512,
            temperature=0.0,
            timeout=timeout_s,
            enable_thinking=False,
        )
        m = re.search(r"```(?:json)?\s*\n(.*?)```", raw or "", re.DOTALL | re.IGNORECASE)
        body = m.group(1).strip() if m else (raw or "").strip()
        s_i, e_i = body.find("{"), body.rfind("}")
        if s_i != -1 and e_i > s_i:
            obj = json.loads(body[s_i : e_i + 1])
            preset = str(obj.get("preset") or fallback_profile.preset)
            if preset not in ("lesson_quiz", "topic_review", "thpt_mock", "custom"):
                preset = fallback_profile.preset
            profile = ExamProfile(
                preset=preset,
                total_questions=max(1, int(obj.get("total_questions", fallback_profile.total_questions))),
                nb=max(0, int(obj.get("nb", fallback_profile.nb))),
                th=max(0, int(obj.get("th", fallback_profile.th))),
                vd=max(0, int(obj.get("vd", fallback_profile.vd))),
                vdc_breaker=max(0, int(obj.get("vdc_breaker", fallback_profile.vdc_breaker))),
                single_topic=(preset in ("lesson_quiz", "topic_review")),
            )
            pr_raw = obj.get("page_ranges") if isinstance(obj.get("page_ranges"), list) else []
            ranges = tuple(
                (int(r[0]), int(r[1]))
                for r in pr_raw
                if isinstance(r, (list, tuple)) and len(r) == 2 and 1 <= int(r[0]) <= int(r[1])
            )
            ep_raw = obj.get("extra_pages") if isinstance(obj.get("extra_pages"), list) else []
            ec_raw = obj.get("extra_concepts") if isinstance(obj.get("extra_concepts"), list) else []
            scope = LessonScope(
                document_id=document_id,
                page_ranges=ranges or fallback_scope.page_ranges,
                extra_pages=tuple(int(p) for p in ep_raw if str(p).isdigit()),
                extra_concepts=tuple(str(c).strip() for c in ec_raw if str(c).strip()),
            )
            conf = f"Sẽ sinh {profile.summary_vi()} từ {scope.summary_vi()}."
            return profile, scope, conf
    except Exception:  # noqa: BLE001
        pass
    conf = f"Sẽ sinh {fallback_profile.summary_vi()} từ {fallback_scope.summary_vi()}."
    return fallback_profile, fallback_scope, conf
