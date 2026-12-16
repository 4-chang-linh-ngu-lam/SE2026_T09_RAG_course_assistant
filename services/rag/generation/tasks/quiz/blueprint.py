"""QuizSpec (test matrix) and blueprint filling (§5.2, §5.3 [4]).

The matrix uses the vocabulary teachers already use for the "ma trận - bản đặc
tả": section x item type x cognitive level (Biết / Hiểu / Vận dụng). Facts are
assigned to cells without reuse, preferring a matching level hint and varying
fact kinds; cells without enough material are reported before generation.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Literal

from ....search.retrieval_lexical import accent_fold
from ....search.retrieval_plan import terms
from ...contracts.errors import norm_key
from ...runtime.sampling import derive_seed
from .facts import LEVELS
from .knowledge_units import KnowledgeUnit, exercise_owner_label, section_matches
from .presets import default_section_key

ITEM_TYPES = ("single_choice", "multiple_choice", "true_false_4", "short_answer", "short_essay")
PURPOSES = ("PRACTICE", "ASSESSMENT_DRAFT")
MAX_ITEMS_PER_JOB = 100
MAX_FOCUS_TOPIC_CHARS = 300
MAX_INSTRUCTION_CHARS = 300
LEVEL_LABELS = {"biet": "Biết", "hieu": "Hiểu", "van_dung": "Vận dụng"}
# Where a row's questions come from: "theory" = facts stated in the lessons;
# "exercise" = new practice problems modelled on exercises printed in the book.
SOURCES = ("theory", "exercise")
CONTENT_MODES = ("theory", "exercise", "mixed")
EXERCISE_ITEM_TYPES = ("single_choice", "short_answer", "short_essay")


ANSWER_FORMATS = ("text", "thpt_4char_numeric")
VISUAL_MODES = ("auto", "prefer", "required", "off")

_MATH_AFFINITY_CUES = (
    "ham so",
    "dao ham",
    "cuc tri",
    "cuc dai",
    "cuc tieu",
    "tiem can",
    "dong bien",
    "nghich bien",
    "do thi",
    "bang bien thien",
    "bang xet dau",
    "bac ba",
    "bac 3",
    "trung phuong",
    "bac 4",
    "phan thuc",
    "don dieu",
    "diem uon",
)
_CHEM_AFFINITY_CUES = (
    "cong thuc cau tao",
    "cau tao phan tu",
    "cau tao hoa hoc",
    "dong phan",
    "nhom chuc",
    "ancol",
    "alcohol",
    "axit cacboxylic",
    "cacboxylic",
    "axit axetic",
    "axit fomic",
    "axit lactic",
    "este",
    "ester",
    "amin",
    "amine",
    "andehit",
    "aldehyde",
    "xeton",
    "ketone",
    "hidrocacbon",
    "hydrocarbon",
    "ankan",
    "anken",
    "ankin",
    "benzen",
    "benzene",
    "phenol",
    "etanol",
    "ethanol",
    "metanol",
    "metan",
    "etilen",
    "axetilen",
    "glucozo",
    "fructozo",
    "saccarozo",
    "glixin",
    "alanin",
    "anilin",
    "toluen",
    "stiren",
    "clobenzen",
    "lien ket pi",
    "mach cacbon",
)


def visual_subject_domain(subject: object) -> Literal["math", "chem"] | None:
    """Subjects whose items may carry an engine-built illustration; ``None`` for all others.

    Word-level match for short Vietnamese stems so "Khoa học tự nhiên" is not read as "Hóa".
    """
    if not isinstance(subject, str) or not subject.strip():
        return None
    norm = accent_fold(norm_key(subject))
    words = set(re.findall(r"[a-z0-9]+", norm))
    if "toan" in words or "math" in norm:
        return "math"
    if "hoa" in words or "chem" in norm:
        return "chem"
    return None


def visual_affinity_score(domain: str | None, text: str) -> int:
    """Count subject-specific visualizable keywords in ``text`` for unit/fact prioritization."""
    if domain not in ("math", "chem") or not isinstance(text, str) or not text.strip():
        return 0
    folded = accent_fold(text)
    cues = _MATH_AFFINITY_CUES if domain == "math" else _CHEM_AFFINITY_CUES
    return sum(1 for cue in cues if cue in folded)


@dataclass(frozen=True)
class MatrixRow:
    section: object          # label str or path list
    type: str
    level: str
    count: int
    source: str = "theory"
    section_key: str | None = None
    points: float | None = None
    answer_format: str | None = None
    visual_mode: str = "auto"


@dataclass(frozen=True)
class QuizOptions:
    distractor_count: int = 3        # single_choice: options = distractors + 1
    option_count: int = 4            # multiple_choice total options
    explanations: bool = True
    parallel_forms: int = 1
    allow_fact_reuse: bool = False


@dataclass(frozen=True)
class QuizSpec:
    class_id: str
    purpose: str
    grade: int
    subject: str
    language: str
    scope: tuple
    matrix: tuple
    options: QuizOptions = field(default_factory=QuizOptions)
    focus_topic: str | None = None   # teacher's free-text focus; a ranking hint, never a filter
    content: str = "theory"          # proposal mix; each matrix row carries its own source

    @property
    def uses_exercises(self) -> bool:
        return self.content != "theory" or any(row.source == "exercise" for row in self.matrix)


def _err(code):
    return ValueError(f"invalid_quiz_spec:{code}")


def parse_quiz_spec(data: dict) -> QuizSpec:
    if not isinstance(data, dict):
        raise _err("object")
    allowed = {"class_id", "purpose", "scope", "grade", "subject", "language", "matrix", "options", "focus_topic",
               "content"}
    if set(data) - allowed:
        raise _err("unknown_field")
    if not isinstance(data.get("class_id"), str) or not data["class_id"]:
        raise _err("class_id")
    if data.get("purpose") not in PURPOSES:
        raise _err("purpose")
    if type(data.get("grade")) is not int or not 6 <= data["grade"] <= 12:
        raise _err("grade")
    subject, language = data.get("subject", ""), data.get("language", "vi")
    if not isinstance(subject, str) or len(subject) > 80 or language not in ("vi", "en"):
        raise _err("subject_language")
    scope = data.get("scope")
    if not isinstance(scope, list) or not scope:
        raise _err("scope")
    for entry in scope:
        if (not isinstance(entry, dict) or not isinstance(entry.get("document_version_id"), str)
                or not isinstance(entry.get("section_paths", []), list)):
            raise _err("scope_entry")
    rows = []
    for row in data.get("matrix") or []:
        if not isinstance(row, dict) or set(row) - {
            "section", "type", "level", "count", "source", "section_key", "points", "answer_format", "visual_mode"
        }:
            raise _err("matrix_row")
        section = row.get("section")
        if not (isinstance(section, str) and section.strip()) and not (
                isinstance(section, list) and section and all(isinstance(s, str) for s in section)):
            raise _err("matrix_section")
        if row.get("type") not in ITEM_TYPES or row.get("level") not in LEVELS:
            raise _err("matrix_type_level")
        if type(row.get("count")) is not int or not 1 <= row["count"] <= MAX_ITEMS_PER_JOB:
            raise _err("matrix_count")
        source = row.get("source") or "theory"
        if source not in SOURCES:
            raise _err("matrix_source")
        if source == "exercise" and row["type"] not in EXERCISE_ITEM_TYPES:
            raise _err("matrix_source_type")
        section_key = row.get("section_key")
        if section_key is not None and (not isinstance(section_key, str) or not 1 <= len(section_key.strip()) <= 32):
            raise _err("matrix_section_key")
        points = row.get("points")
        if points is not None:
            if isinstance(points, bool) or not isinstance(points, (int, float)) or not 0 < float(points) <= 9999.99:
                raise _err("matrix_points")
            points = float(points)
        answer_format = row.get("answer_format")
        if answer_format is not None and answer_format not in ANSWER_FORMATS:
            raise _err("matrix_answer_format")
        raw_vm = row.get("visual_mode")
        visual_mode = "auto" if raw_vm is None else raw_vm
        if not isinstance(visual_mode, str) or visual_mode not in VISUAL_MODES:
            raise _err("matrix_visual_mode")
        rows.append(
            MatrixRow(
                section if isinstance(section, str) else tuple(section),
                row["type"],
                row["level"],
                row["count"],
                source,
                section_key.strip() if isinstance(section_key, str) else None,
                points,
                answer_format,
                visual_mode,
            )
        )
    if sum(r.count for r in rows) > MAX_ITEMS_PER_JOB:
        raise _err("too_many_items")
    raw_options = data.get("options") or {}
    if not isinstance(raw_options, dict) or set(raw_options) - set(QuizOptions.__dataclass_fields__):
        raise _err("options")
    options = QuizOptions(**raw_options)
    if (type(options.distractor_count) is not int or not 2 <= options.distractor_count <= 4
            or type(options.option_count) is not int or not 4 <= options.option_count <= 5
            or type(options.explanations) is not bool
            or type(options.parallel_forms) is not int or not 1 <= options.parallel_forms <= 2
            or type(options.allow_fact_reuse) is not bool):
        raise _err("options")
    if sum(r.count for r in rows) * options.parallel_forms > MAX_ITEMS_PER_JOB:
        raise _err("too_many_items")
    content = data.get("content") or "theory"
    if content not in CONTENT_MODES:
        raise _err("content")
    return QuizSpec(data["class_id"], data["purpose"], data["grade"], subject, language,
                    tuple(scope), tuple(rows), options, _parse_focus_topic(data.get("focus_topic")), content)


def _parse_bounded_text(value, *, max_chars: int, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(code)  # noqa: TRY004 - callers catch ValueError for spec/HTTP validation
    # Collapse whitespace/control characters; the text only ever reaches a prompt
    # as a data field, alongside the rule that evidence stays authoritative.
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if len(text) > max_chars:
        raise ValueError(code)
    return text or None


def _parse_focus_topic(value) -> str | None:
    return _parse_bounded_text(
        value, max_chars=MAX_FOCUS_TOPIC_CHARS, code="invalid_quiz_spec:focus_topic"
    )


def parse_instruction(value) -> str | None:
    return _parse_bounded_text(
        value, max_chars=MAX_INSTRUCTION_CHARS, code="invalid_instruction"
    )


def in_scope(unit: KnowledgeUnit, scope) -> bool:
    for entry in scope:
        if entry["document_version_id"] != unit.document_version_id:
            continue
        paths = entry.get("section_paths") or []
        if not paths or any(section_matches(unit, list(p)) for p in paths):
            return True
    return False


def propose_matrix(units, facts_by_ku: dict, *, total: int, item_types=("single_choice",),
                   source: str = "theory", forms: int = 1) -> list[MatrixRow]:
    """Suggest rows proportional to available facts per section and level.

    The level split follows the facts' own level hints; nothing is assumed
    about a target ratio. Teachers edit the proposal before a job runs.
    ``source="exercise"`` proposes rows from exercise templates only, labelled
    by the lesson that owns the exercise ("Bài 2", not the generic "Bài tập").
    When ``forms > 1``, each proposed row is backed by at least ``count * forms``
    facts so all parallel forms can be filled without fact reuse.
    """
    if (type(total) is not int or not 1 <= total <= MAX_ITEMS_PER_JOB or not item_types
            or not all(t in ITEM_TYPES for t in item_types)
            or source not in SOURCES or type(forms) is not int or not 1 <= forms <= 2):
        raise ValueError("invalid_proposal_request")
    if source == "exercise":
        item_types = tuple(t if t in EXERCISE_ITEM_TYPES else "short_answer" for t in item_types)
    cells: dict[tuple, int] = {}
    for unit in units:
        if unit.exercise != (source == "exercise"):
            continue
        label = (exercise_owner_label(unit) if source == "exercise"
                 else unit.section_path[-1] if unit.section_path else "")
        for fact in facts_by_ku.get(unit.id, []):
            key = (label, fact["level_hint"])
            cells[key] = cells.get(key, 0) + 1
    capacity = {k: v // forms for k, v in cells.items() if v // forms > 0} if forms > 1 else cells
    available = sum(capacity.values())
    if not available:
        return []
    total = min(total, available)
    ordered = sorted(capacity.items(), key=lambda kv: (-kv[1], kv[0]))
    quotas = {k: int(total * v / available) for k, v in ordered}
    for k, _ in ordered:                       # distribute the rounding remainder
        if sum(quotas.values()) >= total:
            break
        if quotas[k] < capacity[k]:
            quotas[k] += 1
    rows, index = [], 0
    for (label, level), count in quotas.items():
        if count:
            rows.append(MatrixRow(label, item_types[index % len(item_types)], level, count, source))
            index += 1
    return rows


def row_source_units(spec: QuizSpec, row_index: int, units, matched_units_by_row: dict | None = None) -> list:
    """Units one matrix row may draw from: lesson units for theory rows, exercise units for exercise rows."""
    row = spec.matrix[row_index]
    if matched_units_by_row is not None and row_index in matched_units_by_row:
        pool = [u for u in matched_units_by_row[row_index] if in_scope(u, spec.scope)]
    else:
        pool = [u for u in units if in_scope(u, spec.scope) and section_matches(u, row.section)]
    want_exercise = row.source == "exercise"
    return [u for u in pool if u.exercise == want_exercise]


def _facts_needed(row: MatrixRow) -> tuple[int, int]:
    if row.source == "exercise":
        return 1, 1
    if row.type == "true_false_4":
        return 1, 3
    if row.level == "van_dung":
        return 1, 3
    return 1, 1


def topic_tokens(text: str | None) -> set[str]:
    if not isinstance(text, str) or not text.strip():
        return set()
    return {accent_fold(t) for t in terms(text) if len(t) >= 2}



def fill_blueprint(
    spec: QuizSpec,
    units,
    facts_by_ku: dict,
    *,
    seed: int,
    matched_units_by_row: dict[int, list] | None = None,
    allow_fact_reuse: bool = False,
    focus_topic: str | None = None,
) -> dict:
    """Assign facts to matrix cells. Returns ``{"slots", "shortages"}``."""
    rng = random.Random(seed)
    units = [u for u in units if in_scope(u, spec.scope)]
    focus_tokens = topic_tokens(focus_topic)
    domain = visual_subject_domain(spec.subject)
    used, kind_use, ku_use_count, slots, shortages = set(), {}, {}, [], []
    fact_use_count: dict[str, int] = {}
    used_pairs: set[tuple[str, str, str]] = set()

    def _overlap(fact: dict) -> int:
        if not focus_tokens:
            return 0
        stmt_tokens = topic_tokens(fact.get("statement", ""))
        return len(focus_tokens & stmt_tokens)

    def _vis_score(unit: KnowledgeUnit, fact: dict, visual_mode: str) -> int:
        if domain is None or visual_mode not in ("prefer", "required"):
            return 0
        return visual_affinity_score(domain, f"{unit.text} {fact.get('statement', '')}")

    # Pass 1: one primary fact per slot, so every cell is served before any
    # slot takes extra context facts.
    forms = spec.options.parallel_forms
    candidates_by_row = {}
    for row_index, row in enumerate(spec.matrix):
        row_units = row_source_units(spec, row_index, units, matched_units_by_row)
        candidates = [(u, f) for u in row_units for f in facts_by_ku.get(u.id, [])]
        rng.shuffle(candidates)
        candidates_by_row[row_index] = candidates
        requested = row.count * forms
        filled = 0
        for n in range(requested):
            pool = [(u, f) for u, f in candidates if f["id"] not in used]
            if not pool:
                break
            if domain is not None and row.visual_mode == "required":
                pool.sort(key=lambda uf: (
                    uf[1]["level_hint"] != row.level,
                    not (_vis_score(uf[0], uf[1], row.visual_mode) > 0),
                    ku_use_count.get(uf[0].id, 0),
                    -_vis_score(uf[0], uf[1], row.visual_mode),
                    -_overlap(uf[1]),
                    kind_use.get(uf[1]["kind"], 0),
                ))
            elif domain is not None and row.visual_mode == "prefer":
                pool.sort(key=lambda uf: (
                    uf[1]["level_hint"] != row.level,
                    ku_use_count.get(uf[0].id, 0),
                    not (_vis_score(uf[0], uf[1], row.visual_mode) > 0),
                    -_overlap(uf[1]),
                    -_vis_score(uf[0], uf[1], row.visual_mode),
                    kind_use.get(uf[1]["kind"], 0),
                ))
            else:
                pool.sort(key=lambda uf: (
                    uf[1]["level_hint"] != row.level,
                    ku_use_count.get(uf[0].id, 0),
                    -_overlap(uf[1]),
                    kind_use.get(uf[1]["kind"], 0),
                ))
            unit, primary = pool[0]
            used.add(primary["id"])
            ku_use_count[unit.id] = ku_use_count.get(unit.id, 0) + 1
            fact_use_count[primary["id"]] = fact_use_count.get(primary["id"], 0) + 1
            used_pairs.add((primary["id"], row.type, row.level))
            kind_use[primary["kind"]] = kind_use.get(primary["kind"], 0) + 1
            slot_id = f"r{row_index}-{n}"
            slots.append({"slot_id": slot_id, "row_index": row_index, "type": row.type, "level": row.level,
                          "ku_id": unit.id, "fact_ids": [primary["id"]], "seed": derive_seed(seed, slot_id),
                          "source": row.source, "form_index": (n % forms) + 1,
                          "section_key": row.section_key or default_section_key(row.type),
                          "points": row.points, "answer_format": row.answer_format,
                          "visual_mode": row.visual_mode})
            filled += 1
        if allow_fact_reuse and filled < requested and candidates:
            for n in range(filled, requested):
                reuse_pool = list(candidates)
                if domain is not None and row.visual_mode == "required":
                    reuse_pool.sort(key=lambda uf: (
                        fact_use_count.get(uf[1]["id"], 0),
                        not (_vis_score(uf[0], uf[1], row.visual_mode) > 0),
                        ku_use_count.get(uf[0].id, 0),
                        (uf[1]["id"], row.type, row.level) in used_pairs,
                        uf[1]["level_hint"] != row.level,
                        -_vis_score(uf[0], uf[1], row.visual_mode),
                        -_overlap(uf[1]),
                        kind_use.get(uf[1]["kind"], 0),
                    ))
                elif domain is not None and row.visual_mode == "prefer":
                    reuse_pool.sort(key=lambda uf: (
                        fact_use_count.get(uf[1]["id"], 0),
                        ku_use_count.get(uf[0].id, 0),
                        not (_vis_score(uf[0], uf[1], row.visual_mode) > 0),
                        (uf[1]["id"], row.type, row.level) in used_pairs,
                        uf[1]["level_hint"] != row.level,
                        -_overlap(uf[1]),
                        -_vis_score(uf[0], uf[1], row.visual_mode),
                        kind_use.get(uf[1]["kind"], 0),
                    ))
                else:
                    reuse_pool.sort(key=lambda uf: (
                        fact_use_count.get(uf[1]["id"], 0),
                        ku_use_count.get(uf[0].id, 0),
                        (uf[1]["id"], row.type, row.level) in used_pairs,
                        uf[1]["level_hint"] != row.level,
                        -_overlap(uf[1]),
                        kind_use.get(uf[1]["kind"], 0),
                    ))
                unit, primary = reuse_pool[0]
                used.add(primary["id"])
                ku_use_count[unit.id] = ku_use_count.get(unit.id, 0) + 1
                fact_use_count[primary["id"]] = fact_use_count.get(primary["id"], 0) + 1
                used_pairs.add((primary["id"], row.type, row.level))
                kind_use[primary["kind"]] = kind_use.get(primary["kind"], 0) + 1
                slot_id = f"r{row_index}-{n}"
                slots.append({"slot_id": slot_id, "row_index": row_index, "type": row.type, "level": row.level,
                              "ku_id": unit.id, "fact_ids": [primary["id"]], "seed": derive_seed(seed, slot_id),
                              "source": row.source, "form_index": (n % forms) + 1,
                              "section_key": row.section_key or default_section_key(row.type),
                              "points": row.points, "answer_format": row.answer_format,
                              "visual_mode": row.visual_mode})
                filled += 1
        if filled < requested:
            shortages.append({"row_index": row_index, "section": row.section, "type": row.type,
                              "level": row.level, "requested": requested, "filled": filled})
    # Pass 2: true/false clusters and "Vận dụng" items may combine up to two more
    # unused facts from the same unit.
    for slot in slots:
        _, most = _facts_needed(spec.matrix[slot["row_index"]])
        for unit, fact in candidates_by_row[slot["row_index"]]:
            if len(slot["fact_ids"]) >= most:
                break
            if unit.id == slot["ku_id"] and fact["id"] not in used:
                used.add(fact["id"])
                slot["fact_ids"].append(fact["id"])
    return {"slots": slots, "shortages": shortages}
