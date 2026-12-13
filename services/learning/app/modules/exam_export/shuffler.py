"""Deterministic THPT exam shuffling, option balancing, and form manifest generation."""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.bank.grading_engine import normalize_question_type

LABELS = "ABCDE"
STMT_LABELS = "abcd"

_POSITION_DEPENDENT_RE = re.compile(
    r"\b("
    r"cả\s+[a-d](\s*,\s*[a-d])*\s+và\s+[a-d]"
    r"|cả\s+hai\s+(phương\s+án|đáp\s+án|ý)"
    r"|tất\s+cả\s+(các\s+)?(phương\s+án|đáp\s+án|ý|câu)\s*(trên)?"
    r"|không\s+có\s+(phương\s+án|đáp\s+án)\s+nào"
    r"|đáp\s+án\s+khác"
    r"|all\s+of\s+the\s+above"
    r"|none\s+of\s+the\s+above"
    r"|both\s+[a-d]\s+and\s+[a-d]"
    r")\b",
    flags=re.IGNORECASE,
)

_LEVEL_ORDER = {"biet": 0, "hieu": 1, "van_dung": 2}

_DEFAULT_PART_TITLES = {
    "PART_1": "PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn.",
    "PART_2": "PHẦN II. Câu trắc nghiệm đúng sai.",
    "PART_3": "PHẦN III. Câu trắc nghiệm trả lời ngắn.",
    "PART_4": "PHẦN IV. Tự luận.",
}

_DEFAULT_PART_BY_TYPE = {
    "single_choice": "PART_1",
    "multiple_choice": "PART_1",
    "true_false": "PART_2",
    "short_answer": "PART_3",
    "short_essay": "PART_4",
}


@dataclass(frozen=True)
class NormalizedOption:
    id: str
    text: str
    is_correct: bool


@dataclass(frozen=True)
class NormalizedStatement:
    id: str
    label: str
    text: str
    truth: bool


@dataclass(frozen=True)
class NormalizedGroup:
    id: str
    section_key: str
    title: str
    stimulus: str
    source_ref: dict[str, Any] | None = None


@dataclass(frozen=True)
class NormalizedSection:
    key: str
    title: str
    instruction: str
    item_type: str
    points_per_item: float | None
    shuffle_items: bool
    shuffle_options: bool


@dataclass(frozen=True)
class NormalizedQuestion:
    id: str
    qtype: str
    prompt: str
    points: float
    section_key: str
    group_id: str | None
    cognitive_level: str | None
    topic: str
    topic_path: str
    explanation: str
    rubric: str
    lock_option_order: bool
    answer_format: str | None
    options: tuple[NormalizedOption, ...] = ()
    statements: tuple[NormalizedStatement, ...] = ()
    expected_answer: str = ""
    accepted_answers: tuple[str, ...] = ()
    manual_grading_required: bool = False
    blocks: tuple[dict[str, Any], ...] = ()
    source: dict[str, Any] | None = None


@dataclass(frozen=True)
class RenderedQuestion:
    number: int
    question_id: str
    qtype: str
    prompt: str
    points: float
    cognitive_level: str | None
    topic: str
    explanation: str
    rubric: str
    options: tuple[tuple[str, str, bool, str], ...] = ()  # (label, text, is_correct, orig_opt_id)
    statements: tuple[NormalizedStatement, ...] = ()
    correct_key_display: str = ""
    answer_format: str | None = None
    blocks: tuple[dict[str, Any], ...] = ()
    group_id: str | None = None
    group_title: str = ""
    group_stimulus: str = ""
    show_group_header: bool = False
    source: dict[str, Any] | None = None


@dataclass(frozen=True)
class RenderedSection:
    key: str
    title: str
    instruction: str
    questions: tuple[RenderedQuestion, ...]


@dataclass(frozen=True)
class ExamForm:
    form_code: str
    header: dict[str, Any]
    sections: tuple[RenderedSection, ...]
    answer_summary: dict[str, Any] = field(default_factory=dict)


def detect_position_dependent_option(text: str) -> bool:
    """Return True if an option references option positions (e.g. 'Cả A và B')."""
    return bool(_POSITION_DEPENDENT_RE.search(text.strip()))


def _form_rng(seed: int, form_code: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}\x1f{form_code}".encode()).digest()
    return random.Random(int.from_bytes(digest[:16], "big"))


def _default_instruction(section_key: str, qtypes: set[str], count: int) -> str:
    if section_key == "PART_1":
        if qtypes == {"multiple_choice"}:
            return f"Thí sinh trả lời từ câu 1 đến câu {count}. Mỗi câu chọn một hoặc nhiều phương án đúng."
        return f"Thí sinh trả lời từ câu 1 đến câu {count}. Mỗi câu hỏi thí sinh chỉ chọn một phương án."
    if section_key == "PART_2":
        return f"Thí sinh trả lời từ câu 1 đến câu {count}. Trong mỗi ý a), b), c), d) ở mỗi câu, thí sinh chọn đúng hoặc sai."
    if section_key == "PART_3":
        return f"Thí sinh trả lời từ câu 1 đến câu {count}."
    return f"Thí sinh trình bày lời giải chi tiết từ câu 1 đến câu {count}."


def _build_header(
    snapshot: dict[str, Any],
    *,
    header_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = snapshot.get("settings") or {}
    raw_header = dict(settings.get("paper_header") or settings.get("paperHeader") or {})
    if header_override:
        for k, v in header_override.items():
            if v is not None and v != "":
                raw_header[k] = v
    duration = (
        raw_header.get("duration_minutes")
        or raw_header.get("durationMinutes")
        or settings.get("duration_minutes")
        or settings.get("durationMinutes")
        or 50
    )
    return {
        "department_name": str(
            raw_header.get("department_name") or raw_header.get("departmentName") or ""
        ).strip(),
        "school_name": str(
            raw_header.get("school_name") or raw_header.get("schoolName") or ""
        ).strip(),
        "exam_title": str(
            raw_header.get("exam_title")
            or raw_header.get("examTitle")
            or settings.get("title")
            or snapshot.get("activity_title")
            or "ĐỀ KIỂM TRA"
        ).strip(),
        "academic_year": str(
            raw_header.get("academic_year") or raw_header.get("academicYear") or ""
        ).strip(),
        "subject_name": str(
            raw_header.get("subject_name")
            or raw_header.get("subjectName")
            or settings.get("topic")
            or snapshot.get("activity_topic")
            or ""
        ).strip(),
        "duration_minutes": int(duration),
        "paper_note": str(
            raw_header.get("paper_note") or raw_header.get("paperNote") or ""
        ).strip(),
    }


def _normalize_question(raw: dict[str, Any]) -> NormalizedQuestion:
    qid = str(raw["id"])
    qtype = normalize_question_type(str(raw["type"]))
    section_key = str(
        raw.get("section_key")
        or raw.get("sectionKey")
        or _DEFAULT_PART_BY_TYPE.get(qtype, "PART_1")
    )
    group_id_raw = raw.get("group_id") or raw.get("groupId")
    group_id = str(group_id_raw).strip() if group_id_raw else None
    cognitive_level = raw.get("cognitive_level") or raw.get("cognitiveLevel")
    topic_path = str(raw.get("topic_path") or raw.get("topicPath") or "").strip()
    topic = str(raw.get("topic") or "").strip()
    answer_format = raw.get("answer_format") or raw.get("answerFormat")
    lock_option_order = bool(raw.get("lock_option_order") or raw.get("lockOptionOrder", False))
    source = raw.get("source") if raw.get("source") is not None else raw.get("sourceRef")

    options: list[NormalizedOption] = []
    statements: list[NormalizedStatement] = []
    expected_answer = ""
    accepted_answers: tuple[str, ...] = ()
    manual_grading_required = bool(
        raw.get("manual_grading_required") or raw.get("manualGradingRequired", False)
    )

    if qtype == "single_choice":
        key_val = raw.get("key")
        if isinstance(key_val, list):
            correct_id = str(key_val[0]) if key_val else ""
        elif isinstance(key_val, str):
            correct_id = key_val
        else:
            correct_id = str(raw.get("correctOptionId") or "")
        for opt in raw.get("options") or []:
            oid = str(opt["id"])
            options.append(
                NormalizedOption(
                    id=oid, text=str(opt.get("text") or ""), is_correct=(oid == correct_id)
                )
            )
    elif qtype == "multiple_choice":
        raw_keys = raw.get("key") if raw.get("key") is not None else raw.get("correctOptionIds")
        correct_ids = {str(x) for x in raw_keys} if isinstance(raw_keys, list) else set()
        for opt in raw.get("options") or []:
            oid = str(opt["id"])
            options.append(
                NormalizedOption(
                    id=oid, text=str(opt.get("text") or ""), is_correct=(oid in correct_ids)
                )
            )
    elif qtype == "true_false":
        key_map = raw.get("key") if isinstance(raw.get("key"), dict) else {}
        for idx, stmt in enumerate(raw.get("statements") or []):
            sid = str(stmt["id"])
            label = str(stmt.get("label") or STMT_LABELS[idx] if idx < 4 else str(idx + 1))
            if sid in key_map:
                truth = bool(key_map[sid])
            elif stmt.get("isCorrect") is not None:
                truth = bool(stmt["isCorrect"])
            else:
                truth = bool(stmt.get("truth", False))
            statements.append(
                NormalizedStatement(
                    id=sid, label=label, text=str(stmt.get("text") or ""), truth=truth
                )
            )
    elif qtype == "short_essay":
        manual_grading_required = True
    else:  # short_answer
        expected_raw = raw.get("expectedAnswer") or raw.get("expected_answer")
        if expected_raw is None and isinstance(raw.get("key"), str):
            expected_raw = raw["key"]
        expected_answer = str(expected_raw or "").strip()
        raw_acc = raw.get("acceptedAnswers") or raw.get("accepted_answers") or []
        accepted_answers = tuple(str(a).strip() for a in raw_acc if str(a).strip())

    raw_blocks = raw.get("blocks") or []
    blocks = tuple(dict(b) for b in raw_blocks if isinstance(b, dict))

    return NormalizedQuestion(
        id=qid,
        qtype=qtype,
        prompt=str(raw.get("prompt") or ""),
        points=float(raw.get("points") or 1.0),
        section_key=section_key,
        group_id=group_id,
        cognitive_level=str(cognitive_level) if cognitive_level else None,
        topic=topic or topic_path,
        topic_path=topic_path,
        explanation=str(raw.get("explanation") or ""),
        rubric=str(raw.get("rubric") or ""),
        lock_option_order=lock_option_order,
        answer_format=str(answer_format) if answer_format else None,
        options=tuple(options),
        statements=tuple(statements),
        expected_answer=expected_answer,
        accepted_answers=accepted_answers,
        manual_grading_required=manual_grading_required,
        blocks=blocks,
        source=source if isinstance(source, dict) else None,
    )


def normalize_exam_snapshot(
    snapshot: dict[str, Any],
    *,
    header_override: dict[str, Any] | None = None,
) -> tuple[
    dict[str, Any],
    list[NormalizedSection],
    dict[str, NormalizedGroup],
    list[NormalizedQuestion],
]:
    """Normalize ActivityVersion snapshot into Exam IR sections, groups, and questions."""
    settings = snapshot.get("settings") or {}
    header = _build_header(snapshot, header_override=header_override)
    questions = [_normalize_question(q) for q in (snapshot.get("questions") or [])]

    raw_groups = settings.get("question_groups") or settings.get("questionGroups") or []
    groups: dict[str, NormalizedGroup] = {}
    for g in raw_groups:
        if not isinstance(g, dict) or not g.get("id"):
            continue
        gid = str(g["id"])
        groups[gid] = NormalizedGroup(
            id=gid,
            section_key=str(g.get("section_key") or g.get("sectionKey") or "PART_1"),
            title=str(g.get("title") or "").strip(),
            stimulus=str(g.get("stimulus") or "").strip(),
            source_ref=g.get("source_ref") or g.get("sourceRef"),
        )

    raw_sections = settings.get("sections") or []
    sections: list[NormalizedSection] = []
    seen_keys: set[str] = set()
    for sec in raw_sections:
        if not isinstance(sec, dict) or not sec.get("key"):
            continue
        skey = str(sec["key"])
        seen_keys.add(skey)
        sec_qs = [q for q in questions if q.section_key == skey]
        qtypes = {q.qtype for q in sec_qs}
        instruction = str(sec.get("instruction") or "").strip()
        if not instruction and sec_qs:
            instruction = _default_instruction(skey, qtypes, len(sec_qs))
        sections.append(
            NormalizedSection(
                key=skey,
                title=str(sec.get("title") or _DEFAULT_PART_TITLES.get(skey, skey)),
                instruction=instruction,
                item_type=str(sec.get("item_type") or sec.get("itemType") or "mixed"),
                points_per_item=(
                    float(sec["points_per_item"])
                    if sec.get("points_per_item") is not None
                    else (
                        float(sec["pointsPerItem"])
                        if sec.get("pointsPerItem") is not None
                        else None
                    )
                ),
                shuffle_items=bool(sec.get("shuffle_items", sec.get("shuffleItems", True))),
                shuffle_options=bool(sec.get("shuffle_options", sec.get("shuffleOptions", True))),
            )
        )

    # Ensure every question belongs to a declared section (backward compatible with legacy exams).
    ordered_default_keys = ["PART_1", "PART_2", "PART_3", "PART_4"]
    extra_keys = sorted({q.section_key for q in questions} - seen_keys)
    fallback_keys = [k for k in ordered_default_keys if k in extra_keys] + [
        k for k in extra_keys if k not in ordered_default_keys
    ]
    for skey in fallback_keys:
        sec_qs = [q for q in questions if q.section_key == skey]
        qtypes = {q.qtype for q in sec_qs}
        sections.append(
            NormalizedSection(
                key=skey,
                title=_DEFAULT_PART_TITLES.get(skey, f"PHẦN {skey}"),
                instruction=_default_instruction(skey, qtypes, len(sec_qs)),
                item_type="mixed",
                points_per_item=None,
                shuffle_items=True,
                shuffle_options=True,
            )
        )

    # Drop empty sections from final rendered exam paper
    populated_keys = {q.section_key for q in questions}
    sections = [s for s in sections if s.key in populated_keys]
    return header, sections, groups, questions


def _block_sort_key(block: list[NormalizedQuestion]) -> int:
    levels = [
        _LEVEL_ORDER[q.cognitive_level]
        for q in block
        if q.cognitive_level in _LEVEL_ORDER
    ]
    return min(levels) if levels else 99


def _order_section_questions(
    sec_questions: list[NormalizedQuestion],
    *,
    shuffle_items: bool,
    sort_by_difficulty: bool,
    rng: random.Random,
) -> list[NormalizedQuestion]:
    # Group contiguous/shared group_id questions into atomic blocks
    blocks: list[list[NormalizedQuestion]] = []
    group_blocks: dict[str, list[NormalizedQuestion]] = {}
    for q in sec_questions:
        if q.group_id:
            if q.group_id not in group_blocks:
                blk: list[NormalizedQuestion] = []
                group_blocks[q.group_id] = blk
                blocks.append(blk)
            group_blocks[q.group_id].append(q)
        else:
            blocks.append([q])

    if sort_by_difficulty:
        tiers: dict[int, list[list[NormalizedQuestion]]] = {}
        for blk in blocks:
            tiers.setdefault(_block_sort_key(blk), []).append(blk)
        ordered_blocks: list[list[NormalizedQuestion]] = []
        for tier_key in sorted(tiers):
            tier_blocks = tiers[tier_key]
            if shuffle_items:
                rng.shuffle(tier_blocks)
            ordered_blocks.extend(tier_blocks)
    elif shuffle_items:
        ordered_blocks = list(blocks)
        rng.shuffle(ordered_blocks)
    else:
        ordered_blocks = blocks

    out: list[NormalizedQuestion] = []
    for blk in ordered_blocks:
        out.extend(blk)
    return out


def _render_question_for_form(
    q: NormalizedQuestion,
    *,
    number: int,
    section: NormalizedSection,
    group: NormalizedGroup | None,
    show_group_header: bool,
    rng: random.Random,
    sc_position_cycle: list[int],
) -> RenderedQuestion:
    rendered_options: tuple[tuple[str, str, bool, str], ...] = ()
    key_display = ""

    if q.qtype == "single_choice" and q.options:
        locked = (
            q.lock_option_order
            or not section.shuffle_options
            or any(detect_position_dependent_option(o.text) for o in q.options)
        )
        if locked:
            ordered = list(q.options)
        else:
            correct_opts = [o for o in q.options if o.is_correct]
            distractors = [o for o in q.options if not o.is_correct]
            if len(correct_opts) == 1 and distractors:
                n = len(q.options)
                if not sc_position_cycle:
                    sc_position_cycle.extend(range(n))
                    rng.shuffle(sc_position_cycle)
                target_pos = sc_position_cycle.pop() % n
                rng.shuffle(distractors)
                ordered = (
                    distractors[:target_pos] + [correct_opts[0]] + distractors[target_pos:]
                )
            else:
                ordered = list(q.options)
                rng.shuffle(ordered)
        rendered_options = tuple(
            (LABELS[idx] if idx < len(LABELS) else str(idx + 1), o.text, o.is_correct, o.id)
            for idx, o in enumerate(ordered)
        )
        correct_labels = [lbl for lbl, _, ok, _ in rendered_options if ok]
        key_display = correct_labels[0] if correct_labels else ""

    elif q.qtype == "multiple_choice" and q.options:
        locked = (
            q.lock_option_order
            or not section.shuffle_options
            or any(detect_position_dependent_option(o.text) for o in q.options)
        )
        ordered = list(q.options)
        if not locked:
            rng.shuffle(ordered)
        rendered_options = tuple(
            (LABELS[idx] if idx < len(LABELS) else str(idx + 1), o.text, o.is_correct, o.id)
            for idx, o in enumerate(ordered)
        )
        key_display = ", ".join(lbl for lbl, _, ok, _ in rendered_options if ok)

    elif q.qtype == "true_false" and q.statements:
        key_display = " ".join(
            f"{stmt.label}-{'Đ' if stmt.truth else 'S'}" for stmt in q.statements
        )

    elif q.qtype == "short_answer":
        key_display = q.expected_answer or "(Chấm tay)"

    else:  # short_essay
        key_display = "(Tự luận)"

    return RenderedQuestion(
        number=number,
        question_id=q.id,
        qtype=q.qtype,
        prompt=q.prompt,
        points=q.points,
        cognitive_level=q.cognitive_level,
        topic=q.topic,
        explanation=q.explanation,
        rubric=q.rubric,
        options=rendered_options,
        statements=q.statements,
        correct_key_display=key_display,
        answer_format=q.answer_format,
        blocks=q.blocks,
        group_id=q.group_id,
        group_title=group.title if group else "",
        group_stimulus=group.stimulus if group else "",
        show_group_header=show_group_header,
        source=q.source,
    )


def generate_exam_forms(
    snapshot: dict[str, Any],
    *,
    form_codes: list[str],
    seed: int,
    sort_by_difficulty: bool = False,
    header_override: dict[str, Any] | None = None,
) -> list[ExamForm]:
    """Generate deterministic permuted exam forms from one approved snapshot."""
    header, sections, groups, questions = normalize_exam_snapshot(
        snapshot, header_override=header_override
    )
    forms: list[ExamForm] = []

    for form_code in form_codes:
        rng = _form_rng(seed, form_code)
        sc_position_cycle: list[int] = []
        rendered_sections: list[RenderedSection] = []
        answer_summary: dict[str, Any] = {}

        for section in sections:
            sec_questions = [q for q in questions if q.section_key == section.key]
            ordered = _order_section_questions(
                sec_questions,
                shuffle_items=section.shuffle_items,
                sort_by_difficulty=sort_by_difficulty,
                rng=rng,
            )
            rendered_qs: list[RenderedQuestion] = []
            seen_groups: set[str] = set()
            section_keys: dict[str, str] = {}

            for idx, q in enumerate(ordered, start=1):
                group = groups.get(q.group_id) if q.group_id else None
                show_group = bool(group and q.group_id not in seen_groups)
                if group and q.group_id:
                    seen_groups.add(q.group_id)
                rq = _render_question_for_form(
                    q,
                    number=idx,
                    section=section,
                    group=group,
                    show_group_header=show_group,
                    rng=rng,
                    sc_position_cycle=sc_position_cycle,
                )
                rendered_qs.append(rq)
                section_keys[str(idx)] = rq.correct_key_display

            rendered_sections.append(
                RenderedSection(
                    key=section.key,
                    title=section.title,
                    instruction=section.instruction,
                    questions=tuple(rendered_qs),
                )
            )
            answer_summary[section.key] = section_keys

        forms.append(
            ExamForm(
                form_code=form_code,
                header=header,
                sections=tuple(rendered_sections),
                answer_summary=answer_summary,
            )
        )

    return forms


def build_forms_manifest(forms: list[ExamForm], *, seed: int) -> dict[str, Any]:
    """Build serializable manifest recording question/option permutations for every form code."""
    return {
        "seed": seed,
        "forms": {
            form.form_code: {
                "sections": [
                    {
                        "key": sec.key,
                        "questions": [
                            {
                                "number": q.number,
                                "question_id": q.question_id,
                                "type": q.qtype,
                                "option_order": [opt[3] for opt in q.options],
                                "correct_key": q.correct_key_display,
                            }
                            for q in sec.questions
                        ],
                    }
                    for sec in form.sections
                ],
                "answer_summary": form.answer_summary,
            }
            for form in forms
        },
    }
