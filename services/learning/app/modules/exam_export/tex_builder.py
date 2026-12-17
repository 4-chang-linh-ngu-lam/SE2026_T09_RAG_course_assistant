"""Render sanitized ExamForm structures into XeLaTeX .tex sources via Jinja2."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from app.modules.exam_export.compiler import ASSET_NAME_RE
from app.modules.exam_export.latex_sanitizer import (
    LatexSanitizationError,
    sanitize_plain_text,
    sanitize_rich_text,
)
from app.modules.exam_export.shuffler import ExamForm, RenderedQuestion, RenderedSection
from app.modules.exam_export.visual_contract import VISUAL_KINDS, VISUAL_PLACEMENTS
from app.modules.exam_export.visual_tex import render_visual_block

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

_HEAVY_MATH_RE = re.compile(r"\\(frac|dfrac|tfrac|sqrt|int|sum|prod|lim|ce)\b")
_DISPLAY_OR_ENV_RE = re.compile(r"\$\$|\\\[|\\begin\{")


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        block_start_string=r"\BLOCK{",
        block_end_string="}",
        variable_start_string=r"\VAR{",
        variable_end_string="}",
        comment_start_string=r"\#{",
        comment_end_string="}",
        trim_blocks=True,
        lstrip_blocks=True,
        autoescape=False,
    )


def choose_option_columns(options: list[str] | tuple[str, ...]) -> int:
    """Select 4, 2, or 1 columns based on weighted visual width of option text."""
    if len(options) != 4:
        return 2 if len(options) in {2, 6} else 1
    max_score = 0.0
    for raw in options:
        if _DISPLAY_OR_ENV_RE.search(raw):
            return 1
        plain = re.sub(r"\\[A-Za-z]+", "xx", raw).replace("$", "")
        heavy_bonus = 6.0 * len(_HEAVY_MATH_RE.findall(raw))
        score = len(plain) + heavy_bonus
        max_score = max(max_score, score)
    if max_score <= 14:
        return 4
    if max_score <= 34:
        return 2
    return 1


def _sanitize_header(header: dict[str, Any]) -> dict[str, Any]:
    dept = sanitize_plain_text(str(header.get("department_name") or ""), field="department_name")
    school = sanitize_plain_text(str(header.get("school_name") or ""), field="school_name")
    return {
        "department_name": dept or "SỞ GIÁO DỤC VÀ ĐÀO TẠO",
        "school_name": school or "TRƯỜNG THPT",
        "exam_title": sanitize_plain_text(
            str(header.get("exam_title") or "ĐỀ KIỂM TRA"), field="exam_title"
        ),
        "academic_year": sanitize_plain_text(
            str(header.get("academic_year") or ""), field="academic_year"
        ),
        "subject_name": sanitize_plain_text(
            str(header.get("subject_name") or ""), field="subject_name"
        ),
        "duration_minutes": int(header.get("duration_minutes") or 50),
        "paper_note": sanitize_plain_text(
            str(header.get("paper_note") or ""), field="paper_note"
        ),
    }


_EXAM_VISUAL_PLACEMENTS = frozenset({"stem", "option"})
_SOLUTION_VISUAL_PLACEMENTS = frozenset({"solution"})


def _sanitize_blocks(
    blocks: tuple[dict[str, Any], ...],
    *,
    qid: str,
    visual_placements: frozenset[str] = _EXAM_VISUAL_PLACEMENTS,
    visuals_only: bool = False,
    option_labels: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Template-ready blocks. Visuals only render in ``visual_placements`` (stem/option for the
    paper, solution for the teacher's answer key); an unknown ``kind`` is refused, never a note.

    A visual bound to an option (``option_id``) is printed under that option's label on this
    form (``option_labels``: original option id → printed label), after the other blocks and
    in label order, so the figure follows its option through shuffling."""
    rendered: list[dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        kind = str(blk.get("kind") or "note")
        if kind in VISUAL_KINDS:
            # An unrecognised placement is treated as "solution": never printed on the paper.
            raw_placement = blk.get("placement", "stem")
            placement = raw_placement if raw_placement in VISUAL_PLACEMENTS else "solution"
            if placement not in visual_placements:
                continue
            drawn = render_visual_block(blk)
            option_label = ""
            if placement == "option" and blk.get("option_id") is not None:
                option_label = (option_labels or {}).get(str(blk["option_id"]), "")
            rendered.append(
                {
                    "kind": kind,
                    "is_visual": True,
                    "placement": placement,
                    "option_label": option_label,
                    "is_fallback": drawn.fallback,
                    "tex_snippet": drawn.tex,
                    "caption": sanitize_rich_text(
                        str(blk.get("caption") or ""),
                        question_id=qid,
                        field=f"blocks[{idx}].caption",
                        preserve_newlines=False,
                    ),
                }
            )
            continue
        if kind not in {"image", "table", "note"}:
            raise LatexSanitizationError(
                "Loại khối nội dung không được hỗ trợ.",
                question_id=qid,
                field=f"blocks[{idx}].kind",
                offending_token=kind[:40],
            )
        if visuals_only:
            continue
        if kind == "image":
            # Only figures fetched for this job carry an ``asset``; the name is generated
            # (fig-<sha16>.png), never taken from question text.
            asset = str(blk.get("asset") or "")
            if ASSET_NAME_RE.match(asset):
                rendered.append(
                    {
                        "kind": "image",
                        "asset": asset,
                        "caption": sanitize_rich_text(
                            str(blk.get("caption") or ""),
                            question_id=qid,
                            field=f"blocks[{idx}].caption",
                            preserve_newlines=False,
                        ),
                    }
                )
            continue
        if kind == "table":
            headers = [
                sanitize_rich_text(
                    str(h), question_id=qid, field=f"blocks[{idx}].headers", preserve_newlines=False
                )
                for h in (blk.get("headers") or [])
            ]
            rows = [
                [
                    sanitize_rich_text(
                        str(cell),
                        question_id=qid,
                        field=f"blocks[{idx}].rows",
                        preserve_newlines=False,
                    )
                    for cell in row
                ]
                for row in (blk.get("rows") or [])
                if isinstance(row, list)
            ]
            col_count = max(len(headers), max((len(r) for r in rows), default=0))
            if col_count >= 1:
                rendered.append(
                    {
                        "kind": "table",
                        "caption": sanitize_rich_text(
                            str(blk.get("caption") or ""),
                            question_id=qid,
                            field=f"blocks[{idx}].caption",
                            preserve_newlines=False,
                        ),
                        "col_spec": "|" + "|".join(["l"] * col_count) + "|",
                        "headers": headers,
                        "rows": rows,
                    }
                )
        else:
            note_text = sanitize_rich_text(
                str(blk.get("text") or ""), question_id=qid, field=f"blocks[{idx}].text"
            )
            if note_text:
                rendered.append(
                    {
                        "kind": "note",
                        "caption": sanitize_rich_text(
                            str(blk.get("caption") or ""),
                            question_id=qid,
                            field=f"blocks[{idx}].caption",
                            preserve_newlines=False,
                        ),
                        "text": note_text,
                    }
                )
    # Stable: unbound blocks keep their order, bound figures follow in printed label order.
    return sorted(rendered, key=lambda b: (bool(b.get("option_label")), b.get("option_label") or ""))


def _format_source_citation(source: dict[str, Any] | None, *, qid: str) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return None
    accessible = source.get("isAccessible")
    if accessible is False or source.get("accessible") is False:
        return {
            "accessible": False,
            "label": "Nguồn tài liệu không còn khả dụng hoặc đã bị thu hồi quyền truy cập.",
            "quotes": [],
        }
    title = str(
        source.get("documentTitle")
        or source.get("title")
        or source.get("displayText")
        or ""
    ).strip()
    locator = str(source.get("locator") or "").strip()
    page = source.get("pageNumber")
    loc_text = locator or (f"Trang {page}" if page else "")
    label_parts = [p for p in (title, loc_text) if p]
    if not label_parts and not source.get("quotes"):
        return None

    quotes_out: list[dict[str, str]] = []
    for q_idx, quote_obj in enumerate(source.get("quotes") or []):
        if not isinstance(quote_obj, dict) or not str(quote_obj.get("quote") or "").strip():
            continue
        stmt_label = str(quote_obj.get("statementLabel") or "").strip()
        q_page = quote_obj.get("pageNumber")
        raw_quote = str(quote_obj["quote"])
        quote_field = f"quotes[{q_idx}].quote"
        try:
            safe_quote = sanitize_rich_text(
                raw_quote,
                question_id=qid,
                field=quote_field,
                preserve_newlines=False,
            )
        except LatexSanitizationError:
            safe_quote = sanitize_plain_text(
                raw_quote,
                question_id=qid,
                field=quote_field,
            )
        quotes_out.append(
            {
                "statement_label": sanitize_plain_text(
                    stmt_label, question_id=qid, field=f"quotes[{q_idx}].statementLabel"
                ),
                "page_label": f"tr. {q_page}" if q_page else "",
                "quote": safe_quote,
            }
        )

    return {
        "accessible": True,
        "label": sanitize_plain_text(
            " · ".join(label_parts), question_id=qid, field="source.label"
        ),
        "quotes": quotes_out,
    }


def _question_ctx(
    q: RenderedQuestion,
    *,
    visual_placements: frozenset[str] = _EXAM_VISUAL_PLACEMENTS,
    solution_visuals: bool = False,
) -> dict[str, Any]:
    raw_option_texts = [opt[1] for opt in q.options]
    cols = choose_option_columns(raw_option_texts) if q.options else 1
    drawn = _sanitize_blocks(
        q.blocks,
        qid=q.question_id,
        visual_placements=visual_placements,
        option_labels={opt[3]: opt[0] for opt in q.options},
    )
    opt_rows: list[list[dict[str, str]]] = []
    if q.options:
        rendered_opts = [
            {
                "label": opt[0],
                "text": sanitize_rich_text(
                    opt[1],
                    question_id=q.question_id,
                    field=f"options[{idx}]",
                    preserve_newlines=False,
                ),
            }
            for idx, opt in enumerate(q.options)
        ]
        if cols > 1:
            for start in range(0, len(rendered_opts), cols):
                row = rendered_opts[start : start + cols]
                while len(row) < cols:
                    row.append({"label": "", "text": ""})
                opt_rows.append(row)
        else:
            opt_rows = [[item] for item in rendered_opts]

    return {
        "number": q.number,
        "question_id": q.question_id,
        "qtype": q.qtype,
        "prompt": sanitize_rich_text(q.prompt, question_id=q.question_id, field="prompt"),
        "points_label": f"{q.points:g}",
        "option_cols": cols,
        "option_rows": opt_rows,
        "options_flat": [
            {
                "label": opt[0],
                "text": sanitize_rich_text(
                    opt[1],
                    question_id=q.question_id,
                    field=f"options[{idx}]",
                    preserve_newlines=False,
                ),
            }
            for idx, opt in enumerate(q.options)
        ],
        "statements": [
            {
                "label": stmt.label,
                "text": sanitize_rich_text(
                    stmt.text,
                    question_id=q.question_id,
                    field=f"statements[{idx}]",
                    preserve_newlines=False,
                ),
                "truth_label": "Đúng" if stmt.truth else "Sai",
            }
            for idx, stmt in enumerate(q.statements)
        ],
        "blocks": [b for b in drawn if not b.get("option_label")],
        # Figures of options, in printed label order: laid out two per row under their labels.
        "option_figures": [b for b in drawn if b.get("option_label")],
        "solution_blocks": (
            _sanitize_blocks(
                q.blocks,
                qid=q.question_id,
                visual_placements=_SOLUTION_VISUAL_PLACEMENTS,
                visuals_only=True,
            )
            if solution_visuals
            else []
        ),
        "show_group_header": q.show_group_header,
        "group_title": sanitize_rich_text(
            q.group_title, question_id=q.question_id, field="group_title", preserve_newlines=False
        ),
        "group_stimulus": sanitize_rich_text(
            q.group_stimulus, question_id=q.question_id, field="group_stimulus"
        ),
        "correct_key_display": sanitize_plain_text(
            q.correct_key_display, question_id=q.question_id, field="correct_key"
        ),
        "explanation": sanitize_rich_text(
            q.explanation, question_id=q.question_id, field="explanation"
        ),
        "rubric": sanitize_rich_text(q.rubric, question_id=q.question_id, field="rubric"),
        "citation": _format_source_citation(q.source, qid=q.question_id),
    }


def _section_ctx(
    sec: RenderedSection,
    *,
    visual_placements: frozenset[str] = _EXAM_VISUAL_PLACEMENTS,
    solution_visuals: bool = False,
) -> dict[str, Any]:
    return {
        "key": sec.key,
        "title": sanitize_plain_text(sec.title, field=f"section.{sec.key}.title"),
        "instruction": sanitize_plain_text(
            sec.instruction, field=f"section.{sec.key}.instruction"
        ),
        "questions": [
            _question_ctx(
                q, visual_placements=visual_placements, solution_visuals=solution_visuals
            )
            for q in sec.questions
        ],
    }


def _has_visual_blocks(sections: list[dict[str, Any]], key: str) -> bool:
    """True when the document draws at least one visual (it then needs tikz/pgfplots/tkz-tab)."""
    return any(
        blk.get("is_visual")
        for sec in sections
        for question in sec["questions"]
        for blk in question[key] + (question.get("option_figures") or [] if key == "blocks" else [])
    )


def render_exam_tex(form: ExamForm) -> str:
    env = _jinja_env()
    tpl = env.get_template("thpt_exam.tex.j2")
    sections = [_section_ctx(sec) for sec in form.sections]
    return tpl.render(
        form_code=sanitize_plain_text(form.form_code, field="form_code"),
        header=_sanitize_header(form.header),
        sections=sections,
        has_visual_blocks=_has_visual_blocks(sections, "blocks"),
    )


def render_answer_table_tex(forms: list[ExamForm]) -> str:
    env = _jinja_env()
    tpl = env.get_template("thpt_answer_table.tex.j2")
    primary = forms[0]
    header = _sanitize_header(primary.header)

    sections_out: list[dict[str, Any]] = []
    for sec in primary.sections:
        q_count = len(sec.questions)
        rows: list[dict[str, Any]] = []
        for num in range(1, q_count + 1):
            answers = [
                sanitize_plain_text(
                    str(form.answer_summary.get(sec.key, {}).get(str(num), "")),
                    field=f"answer.{form.form_code}.{sec.key}.{num}",
                )
                for form in forms
            ]
            rows.append({"number": num, "answers": answers})
        sections_out.append(
            {
                "key": sec.key,
                "title": sanitize_plain_text(sec.title, field=f"section.{sec.key}.title"),
                "rows": rows,
            }
        )

    return tpl.render(
        header=header,
        form_codes=[sanitize_plain_text(f.form_code, field="form_code") for f in forms],
        col_spec="|c|" + "|".join(["c"] * len(forms)) + "|",
        sections=sections_out,
    )


def render_solutions_tex(form: ExamForm, *, audience_mode: str) -> str:
    env = _jinja_env()
    tpl = env.get_template("thpt_solutions.tex.j2")
    # Solution-placed visuals are the teacher's: a student-safe key never carries them.
    sections = [
        _section_ctx(
            sec,
            visual_placements=frozenset(),
            solution_visuals=(audience_mode == "TEACHER_FULL"),
        )
        for sec in form.sections
    ]
    return tpl.render(
        form_code=sanitize_plain_text(form.form_code, field="form_code"),
        header=_sanitize_header(form.header),
        include_sources=(audience_mode == "TEACHER_FULL" or audience_mode == "STUDENT_SAFE"),
        audience_mode=audience_mode,
        sections=sections,
        has_visual_blocks=_has_visual_blocks(sections, "solution_blocks"),
    )


def render_bubble_sheet_tex(form: ExamForm) -> str:
    env = _jinja_env()
    tpl = env.get_template("thpt_bubble_sheet.tex.j2")
    counts = {sec.key: len(sec.questions) for sec in form.sections}
    return tpl.render(
        header=_sanitize_header(form.header),
        part1_count=min(max(counts.get("PART_1", 18), 1), 40),
        part2_count=min(max(counts.get("PART_2", 4), 1), 8),
        part3_count=min(max(counts.get("PART_3", 6), 1), 6),
    )


def render_matrix_tex(form: ExamForm, snapshot: dict[str, Any]) -> str:
    env = _jinja_env()
    tpl = env.get_template("thpt_matrix.tex.j2")
    header = _sanitize_header(form.header)
    settings = snapshot.get("settings") or {}
    explicit_rows = settings.get("matrix_snapshot") or settings.get("matrixSnapshot") or []

    level_totals = {"biet": [0, 0.0], "hieu": [0, 0.0], "van_dung": [0, 0.0], "other": [0, 0.0]}
    total_points = 0.0
    total_items = 0
    topic_rows: list[dict[str, Any]] = []

    if explicit_rows:
        grouped: dict[str, dict[str, Any]] = {}
        for row in explicit_rows:
            if not isinstance(row, dict):
                continue
            topic = str(row.get("topic") or "Chung").strip()
            lvl = str(row.get("cognitive_level") or row.get("cognitiveLevel") or "other")
            cnt = int(row.get("count") or 0)
            pts = float(row.get("points") or 0.0)
            entry = grouped.setdefault(
                topic,
                {
                    "topic": sanitize_plain_text(topic, field="matrix.topic"),
                    "biet": 0,
                    "hieu": 0,
                    "van_dung": 0,
                    "other": 0,
                    "count": 0,
                    "points": 0.0,
                },
            )
            bucket = lvl if lvl in {"biet", "hieu", "van_dung"} else "other"
            entry[bucket] += cnt
            entry["count"] += cnt
            entry["points"] += pts
            level_totals[bucket][0] += cnt
            level_totals[bucket][1] += pts
            total_items += cnt
            total_points += pts
        topic_rows = list(grouped.values())
    else:
        grouped_counts: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"biet": 0, "hieu": 0, "van_dung": 0, "other": 0, "count": 0, "points": 0.0}
        )
        for sec in form.sections:
            for q in sec.questions:
                tname = q.topic or sec.key
                bucket = q.cognitive_level if q.cognitive_level in {"biet", "hieu", "van_dung"} else "other"
                grouped_counts[tname][bucket] += 1
                grouped_counts[tname]["count"] += 1
                grouped_counts[tname]["points"] += q.points
                level_totals[bucket][0] += 1
                level_totals[bucket][1] += q.points
                total_items += 1
                total_points += q.points
        for tname, vals in grouped_counts.items():
            topic_rows.append({"topic": sanitize_plain_text(tname, field="matrix.topic"), **vals})

    for row in topic_rows:
        pct = (row["points"] / total_points * 100.0) if total_points > 0 else 0.0
        row["points_label"] = f"{row['points']:g}"
        row["pct_label"] = f"{pct:.1f}\\%"

    return tpl.render(
        header=header,
        rows=topic_rows,
        total_items=total_items,
        total_points_label=f"{total_points:g}",
        biet_count=level_totals["biet"][0],
        hieu_count=level_totals["hieu"][0],
        van_dung_count=level_totals["van_dung"][0],
        other_count=level_totals["other"][0],
        biet_pct=f"{(level_totals['biet'][1] / total_points * 100.0) if total_points > 0 else 0.0:.1f}\\%",
        hieu_pct=f"{(level_totals['hieu'][1] / total_points * 100.0) if total_points > 0 else 0.0:.1f}\\%",
        van_dung_pct=f"{(level_totals['van_dung'][1] / total_points * 100.0) if total_points > 0 else 0.0:.1f}\\%",
    )


def build_export_tex_bundle(
    forms: list[ExamForm],
    snapshot: dict[str, Any],
    *,
    audience_mode: str,
    artifacts: list[str],
) -> dict[str, str]:
    """Generate mapping of logical .tex filenames to sanitized XeLaTeX sources."""
    wanted = set(artifacts)
    bundle: dict[str, str] = {}

    if {"exam_pdfs", "merged_exam_pdf", "tex_source_zip"} & wanted:
        for form in forms:
            bundle[f"De_{form.form_code}.tex"] = render_exam_tex(form)

    if {"answer_table_pdf", "tex_source_zip"} & wanted:
        bundle["Dap_an_tong_hop.tex"] = render_answer_table_tex(forms)

    if {"solutions_pdf", "tex_source_zip"} & wanted:
        bundle["Loi_giai_chi_tiet.tex"] = render_solutions_tex(
            forms[0], audience_mode=audience_mode
        )

    if {"bubble_sheet_pdf", "tex_source_zip"} & wanted:
        bundle["Phieu_to_THPT_2025.tex"] = render_bubble_sheet_tex(forms[0])

    if {"matrix_pdf", "tex_source_zip"} & wanted:
        bundle["Ma_tran_dac_ta.tex"] = render_matrix_tex(forms[0], snapshot)

    return bundle
