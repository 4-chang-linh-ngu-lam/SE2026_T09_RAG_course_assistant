"""Reusable HTML/KaTeX/PDF exam exporter using ``geometry_engine`` SVG renderers.

All visual rules baked in:
- Uniform Times New Roman body font + ``.katex { font-size: 1.0em !important; }``
- Standalone numbers/units unwrapped from ``$...$`` so prose height never jumps
- Every diagram / grouped frequency table centered BELOW the question stem
- Safe per-line LaTeX tokenization so a stray ``$`` can never bleed across questions
- Auto diagram selection from ``visual_intent`` / stem hints (no hardcoded question numbers)
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .geometry_engine import (
    convert_inline_freq_to_html_table,
    render_box_3d_svg,
    render_generic_spec_svg,
    render_pyramid_sabc_svg,
    render_regular_pyramid_sabcd_svg,
    render_region_2d_svg,
    render_revolution_profile_svg,
    render_sloped_roof_3d_svg,
    render_variation_table_svg,
    render_velocity_graph_svg,
)


@dataclass(frozen=True)
class ExamRenderItem:
    number: int
    stem: str
    item_type: str = "short_answer"  # single_choice | true_false_4 | short_answer
    options: Sequence[tuple[str, str]] = field(default_factory=tuple)
    statements: Sequence[tuple[str, str]] = field(default_factory=tuple)
    answer: str = ""
    core_insight: str = ""
    solution: Sequence[str] = field(default_factory=tuple)
    visual_intent: str = ""
    svg_override: str = ""
    svg_spec: dict | None = None


def normalize_exam_latex(text: str) -> str:
    s = (text or "").replace("\t", " ").replace("\r", "")
    # Unwrap ONLY standalone temperatures "$200^\circ\text{C}$" (preserve trailing "$" closing a larger formula like "$T(0) = 200^\circ\text{C}$")
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*\^\s*\{\s*\\circ\s*\}\s*\\text\{\s*C\s*\}\$", r"\1°C", s)
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*\^\s*\\circ\s*\\text\{\s*C\s*\}\$?", r"\1°C", s)
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*\^\s*\\circ\s*\\text\{\s*C\s*\}", r"\1°C", s)
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*\\text\{\s*([a-zA-Z0-9/%° ]+?)\s*\}\$", r"\1 \2", s)
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\$", r"\1", s)
    s = s.replace(r"\n =", r"\vec{n} =")
    s = s.replace("\neq", r"\neq")
    s = re.sub(r"(\d)\s*\n\s*eq\s*(\d)", r"\1 \\neq \2", s)
    s = s.replace(r"\(", "$").replace(r"\)", "$")
    s = s.replace("$/\\text{kg}$", "/kg").replace("$/\\text{m}$", "/m").replace("$/\\text{cm}$", "/cm")
    s = re.sub(r"\(-\\?inf;\s*([^)]+)\)", lambda m: f"$(-\\infty; {m.group(1)})$", s)
    s = re.sub(
        r"(?<!\$)(?<![A-Za-z])R(\s*\\setminus\s*\\\{[^}]+\\\})(?!\$)",
        lambda m: f"$\\mathbb{{R}}{m.group(1)}$",
        s,
    )
    s = re.sub(r"\n\s*\$\s*(?=\n|$)", "\n", s)
    s = re.sub(r"\${3,}", "$$", s)
    # Wrap bare \sqrt{...} (and optional "= number") that appeared outside $...$
    def _wrap_bare_sqrt(seg: str) -> str:
        return re.sub(r"(\\sqrt\{[^{}]+\}(?:\s*=\s*\d+(?:[.,]\d+)?)?)", lambda m: f"${m.group(1)}$", seg)

    parts = re.split(r"(\$\$[\s\S]+?\$\$|\$[^$]+?\$)", s)
    s = "".join(p if p.startswith("$") else _wrap_bare_sqrt(p) for p in parts)
    # Auto-close a single unclosed inline "$" at end of a sentence/statement (e.g. "bằng $2\sqrt{53}\text{ m}.")
    out_lines = []
    for ln in s.splitlines():
        if "$$" not in ln and ln.count("$") % 2 == 1:
            ln = re.sub(r"(\$[^$]+?)([.,;:]?)$", lambda m: f"{m.group(1)}${m.group(2)}", ln)
        out_lines.append(ln)
    return "\n".join(out_lines).strip()


def _render_math_safe(line: str) -> str:
    tokens: list[str] = []

    def _save(m: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(m.group(0))
        return f"@@M{idx}@@"

    s = re.sub(r"\$\$[^$]+?\$\$", _save, line)
    s = re.sub(r"(?<!\$)\$(?!\$)([^$]+?)(?<!\$)\$(?!\$)", _save, s)
    s = html.escape(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
    for idx, tok in enumerate(tokens):
        s = s.replace(f"@@M{idx}@@", tok.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return s


def _visible_opt_len(v: str) -> int:
    t = re.sub(r"\\[a-zA-Z]+", "X", v)
    t = re.sub(r"[\${}\^_]", "", t)
    return len(t.strip())


def select_auto_svg(item: ExamRenderItem) -> str:
    """Choose a deterministic SVG diagram from ``svg_override``, ``svg_spec``, ``visual_intent``, or stem cues."""
    if item.svg_override:
        return item.svg_override
    if item.svg_spec:
        rendered = render_generic_spec_svg(item.svg_spec)
        if rendered:
            return rendered
    hint = f"{item.visual_intent} {item.stem}".lower()
    if "hình hộp" in hint:
        bottom_first = ("đáy dưới" in hint and "$a$" in hint) or ("đáy trên" in hint and "c'" in hint)
        return render_box_3d_svg(width=205, height=130, bottom_first=bottom_first)
    if ("hình chóp" in hint or "khối chóp" in hint) and "s.abcd" in hint:
        return render_regular_pyramid_sabcd_svg(width=190, height=160)
    if ("hình chóp" in hint or "khối chóp" in hint) and "s.abc" in hint:
        return render_pyramid_sabc_svg(width=180, height=150)
    if "mái che" in hint and "a(6,0,0)" in hint.replace(" ", ""):
        return render_sloped_roof_3d_svg(width=290, height=215)
    if "vận tốc" in hint and "20-2t" in hint.replace(" ", ""):
        return render_velocity_graph_svg(width=290, height=166)
    if "chậu" in hint and "parabol" in hint and "tròn xoay" in hint:
        return render_revolution_profile_svg(width=215, height=165)
    if "|y - x^2|" in hint and "|y + x^2|" in hint:
        return render_region_2d_svg(width=240, height=170)
    if "bảng biến thiên" in hint and "x = -1" in hint:
        return render_variation_table_svg(
            x_vals=["-∞", "-1", "1", "+∞"],
            signs=["+", "−", "+"],
            y_top=["", "2", "", "+∞"],
            y_bottom=["-∞", "", "-2", ""],
            arrows=[("low", "high"), ("high", "low"), ("low", "high")],
            width=390,
            height=124,
        )
    return ""


def _convert_md_tables(text: str) -> str:
    """Convert contiguous Markdown pipe-tables (`| ... |`) into clean bordered HTML tables."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
            block: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = []
            for r in block:
                cells = [c.strip() for c in r.strip("|").split("|")]
                if all(re.fullmatch(r":?-+:?", c.replace(" ", "")) for c in cells):
                    continue
                rows.append(cells)
            if len(rows) >= 2:
                # Detect Vietnamese variation / sign table (first col: x / f'(x) / y')
                r0_lbl = re.sub(r"[\$\s]", "", rows[0][0]).lower()
                r1_lbl = re.sub(r"[\$\s]", "", rows[1][0]).lower()
                is_bxd = r0_lbl == "x" and ("'" in r1_lbl or "y'" in r1_lbl)
                if is_bxd:
                    x_cells = [c for c in rows[0][1:] if c.strip() != ""]
                    s_cells = [c for c in rows[1][1:] if c.strip() != ""]
                    # Interleave x critical values and sign/zero cells for exact alignment
                    # Expected: len(s_cells) == 2*len(x_cells) - 3 (e.g. 4 x-vals -> 5 cells: +, 0, -, 0, +)
                    n_cols = max(2 * len(x_cells) - 1, len(s_cells) + 2)
                    top_tds = [f'<th>{_render_math_safe(rows[0][0])}</th>']
                    bot_tds = [f'<th>{_render_math_safe(rows[1][0])}</th>']
                    if len(s_cells) == 2 * len(x_cells) - 3:
                        for k, xv in enumerate(x_cells):
                            top_tds.append(f"<td>{_render_math_safe(xv)}</td>")
                            if k < len(x_cells) - 1:
                                top_tds.append("<td></td>")
                        bot_tds.append("<td></td>")
                        for sv in s_cells:
                            bot_tds.append(f"<td>{_render_math_safe(sv)}</td>")
                        bot_tds.append("<td></td>")
                    else:
                        # Fallback: preserve raw cells without forced box border
                        for c in rows[0][1:]:
                            top_tds.append(f"<td>{_render_math_safe(c)}</td>")
                        for c in rows[1][1:]:
                            bot_tds.append(f"<td>{_render_math_safe(c)}</td>")
                    out.append(f'@@BXD:<tr>{"".join(top_tds)}</tr><tr>{"".join(bot_tds)}</tr>@@')
                else:
                    trs = []
                    for r_idx, cells in enumerate(rows):
                        tds = []
                        for c_idx, cell in enumerate(cells):
                            tag = "th" if (r_idx == 0 or c_idx == 0) else "td"
                            tds.append(f"<{tag}>{_render_math_safe(cell)}</{tag}>")
                        trs.append("<tr>" + "".join(tds) + "</tr>")
                    out.append(f'@@TBL:{"".join(trs)}@@')
            else:
                out.extend(block)
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def _wrap_bare_latex_option(text: str) -> str:
    """If an option contains LaTeX commands without any `$`, wrap the whole option in `$...$`."""
    s = text.strip()
    if not s or "$" in s:
        return s
    if re.search(r"\\(?:frac|int|pi|vec|infty|ln|log|sin|cos|tan|sqrt|cdot|times|le|ge|ne|setminus|mathbb)(?![a-zA-Z])", s):
        return f"${s}$"
    return s


def _convert_latex_array_tables(text: str) -> str:
    """Convert `$$\\begin{array}...\\end{array}$$` blocks into bordered HTML tables."""
    pat = re.compile(r"\$\$\s*\\begin\{array\}\{[^}]+\}([\s\S]*?)\\end\{array\}\s*\$\$")

    def _repl(m: re.Match[str]) -> str:
        body = m.group(1).replace(r"\hline", "")
        raw_rows = [r.strip() for r in body.split(r"\\") if r.strip()]
        if len(raw_rows) < 2:
            return m.group(0)
        trs = []
        for r_idx, row in enumerate(raw_rows):
            cells = [c.strip() for c in row.split("&")]
            tds = []
            for c_idx, cell in enumerate(cells):
                # Unwrap \text{...} for clean table header text
                cell_clean = re.sub(r"\\text\{([^{}]+)\}", r"\1", cell)
                tag = "th" if (r_idx == 0 or c_idx == 0) else "td"
                tds.append(f"<{tag}>{_render_math_safe(cell_clean)}</{tag}>")
            trs.append("<tr>" + "".join(tds) + "</tr>")
        return f'\n@@TBL:{"".join(trs)}@@\n'

    return pat.sub(_repl, text)


def _render_stem_block(num: int, stem: str) -> tuple[str, str]:
    norm = normalize_exam_latex(stem)
    norm = _convert_latex_array_tables(norm)
    norm = _convert_md_tables(norm)
    norm, freq_tbl = convert_inline_freq_to_html_table(norm, row_label="Nhóm giá trị", count_label="Tần số")
    lines = [ln.strip() for ln in norm.splitlines() if ln.strip() and ln.strip() != "$"]
    if not lines:
        return f'<p><span class="q-num">Câu {num}.</span></p>', freq_tbl
    out: list[str] = []
    first_done = False
    for ln in lines:
        if ln.startswith("@@BXD:") and ln.endswith("@@"):
            if not first_done:
                out.append(f'<p><span class="q-num">Câu {num}.</span></p>')
                first_done = True
            out.append(f'<div class="fig-center"><table class="bxd-tbl">{ln[6:-2]}</table></div>')
        elif ln.startswith("@@TBL:") and ln.endswith("@@"):
            if not first_done:
                out.append(f'<p><span class="q-num">Câu {num}.</span></p>')
                first_done = True
            out.append(f'<div class="fig-center"><table class="freq-tbl">{ln[6:-2]}</table></div>')
        elif not first_done:
            out.append(f'<p><span class="q-num">Câu {num}.</span> {_render_math_safe(ln)}</p>')
            first_done = True
        elif ln.startswith(("-", "+")):
            out.append(f'<div class="sub-bullet">– {_render_math_safe(ln.lstrip("-+ ").strip())}</div>')
        else:
            out.append(f"<p>{_render_math_safe(ln)}</p>")
    return "".join(out), freq_tbl


def build_exam_html(
    *,
    title: str = "KỲ THI THỬ TỐT NGHIỆP THPT NĂM 2026",
    subtitle: str = "Môn thi: TOÁN",
    duration_line: str = "Thời gian làm bài: 90 phút, không kể thời gian phát đề",
    exam_code: str = "2026",
    org_line_1: str = "LUMI ACADEMY",
    org_line_2: str = "TỔ TOÁN - TIN",
    p1_items: Sequence[ExamRenderItem] = (),
    p2_items: Sequence[ExamRenderItem] = (),
    p3_items: Sequence[ExamRenderItem] = (),
    include_solutions: bool = True,
) -> str:
    """Render a complete, print-ready A4 KaTeX HTML exam matching official Vietnamese layout."""
    total_q = len(p1_items) + len(p2_items) + len(p3_items)

    def _fig_div(item: ExamRenderItem, freq_tbl: str) -> str:
        svg = select_auto_svg(item)
        blocks = []
        if freq_tbl:
            blocks.append(f'<div class="fig-center">{freq_tbl}</div>')
        if svg:
            blocks.append(f'<div class="fig-center">{svg}</div>')
        return "".join(blocks)

    p1_html = []
    for it in p1_items:
        stem_html, freq_tbl = _render_stem_block(it.number, it.stem)
        max_len = max((_visible_opt_len(v) for _, v in it.options), default=0)
        grid_cls = "opts-4" if max_len <= 18 else ("opts-2" if max_len <= 38 else "opts-1")
        opts_html = f'<div class="{grid_cls}">' + "".join(
            f"<div><b>{html.escape(k)}.</b> {_render_math_safe(_wrap_bare_latex_option(normalize_exam_latex(v)))}</div>" for k, v in it.options
        ) + "</div>"
        p1_html.append(f'<div class="q-item">{stem_html}{_fig_div(it, freq_tbl)}{opts_html}</div>')

    p2_html = []
    for it in p2_items:
        # Strip any duplicated a)-d) lines already echoed inside stem by the LLM
        clean_stem = it.stem
        if it.statements:
            clean_stem = re.sub(r"\n\s*(?:-\s*)?\*{0,2}[a-d]\)\*{0,2}\s+.*", "", clean_stem).strip()
        stem_html, freq_tbl = _render_stem_block(it.number, clean_stem)
        stmts_html = "".join(
            f'<div class="tf-row"><b>{html.escape(lbl)})</b> {_render_math_safe(normalize_exam_latex(txt))}</div>'
            for lbl, txt in it.statements
        )
        p2_html.append(f'<div class="q-item">{stem_html}{_fig_div(it, freq_tbl)}{stmts_html}</div>')

    boxes = '<span class="ans-boxes">Câu trả lời: <i></i><i></i><i></i><i></i></span>'
    p3_html = []
    for it in p3_items:
        stem_html, freq_tbl = _render_stem_block(it.number, it.stem)
        p3_html.append(f'<div class="q-item">{stem_html}{_fig_div(it, freq_tbl)}<div class="ans-row">{boxes}</div></div>')

    sections = []
    if p1_html:
        sections.append(
            f'<div class="sec-title">PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn. '
            f'<span>Thí sinh trả lời từ câu 1 đến câu {len(p1_items)}. Mỗi câu hỏi thí sinh chỉ chọn một phương án.</span></div>'
            + "".join(p1_html)
        )
    if p2_html:
        sections.append(
            f'<div class="sec-title">PHẦN II. Câu trắc nghiệm đúng sai. '
            f'<span>Thí sinh trả lời từ câu 1 đến câu {len(p2_items)}. Trong mỗi ý a), b), c), d) chọn đúng hoặc sai.</span></div>'
            + "".join(p2_html)
        )
    if p3_html:
        sections.append(
            f'<div class="sec-title">PHẦN III. Câu trắc nghiệm trả lời ngắn. '
            f'<span>Thí sinh trả lời từ câu 1 đến câu {len(p3_items)}.</span></div>'
            + "".join(p3_html)
        )

    ans_block = ""
    if include_solutions:
        parts = ['<div class="page-break"></div><h2 class="ans-h2">ĐÁP ÁN &amp; HƯỚNG DẪN GIẢI CHI TIẾT</h2>']
        if p1_items:
            row = " · ".join(f"{it.number}.{html.escape(it.answer)}" for it in p1_items if it.answer)
            parts.append(f"<h3>Phần I</h3><p>{row}</p>")
        for label, group in (("Phần II", p2_items), ("Phần III", p3_items)):
            if not group:
                continue
            parts.append(f"<h3>{label}</h3>")
            for it in group:
                parts.append(f'<p><strong>Câu {it.number}:</strong> <code>{html.escape(it.answer)}</code></p>')
                if it.core_insight:
                    parts.append(f'<div class="sol-ins"><em>Insight:</em> {_render_math_safe(normalize_exam_latex(it.core_insight))}</div>')
                for step in it.solution:
                    parts.append(f'<div class="sol-step">{_render_math_safe(normalize_exam_latex(step))}</div>')
        ans_block = "".join(parts)

    return f"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8"/>
<title>{html.escape(title)} - Mã đề {html.escape(exam_code)}</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"
  onload="renderMathInElement(document.body, {{
    delimiters: [
      {{left: '$$', right: '$$', display: true}},
      {{left: '$', right: '$', display: false}}
    ],
    throwOnError: false
  }});"></script>
<style>
  @page {{
    size: A4;
    margin: 14mm 14mm 15mm 14mm;
    @bottom-right {{ content: "Trang " counter(page) "/" counter(pages); font-family: "Times New Roman", serif; font-size: 9.5pt; color: #334155; }}
    @bottom-left {{ content: "{html.escape(subtitle)} · Mã đề {html.escape(exam_code)} (Lumi AI)"; font-family: "Times New Roman", serif; font-size: 9.5pt; font-style: italic; color: #475569; }}
  }}
  body {{ font-family: "Times New Roman", Times, serif; font-size: 11pt; line-height: 1.42; color: #111; margin: 0; }}
  .exam-header {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 1.5px solid #111; padding-bottom: 8px; margin-bottom: 8px; }}
  .hdr-left {{ width: 38%; text-align: center; font-size: 10.5pt; }}
  .hdr-right {{ width: 60%; text-align: center; }}
  .hdr-rule {{ width: 90px; border-bottom: 1px solid #111; margin: 3px auto; }}
  .exam-code {{ display: inline-block; border: 1.5px solid #111; padding: 2px 12px; font-weight: bold; font-size: 11pt; margin-top: 4px; }}
  .student-info {{ font-size: 10.5pt; margin: 6px 0 10px; display: flex; justify-content: space-between; }}
  .sec-title {{ font-size: 11pt; margin: 12px 0 6px; font-weight: bold; color: #0f172a; page-break-after: avoid; }}
  .sec-title span {{ font-weight: normal; font-style: italic; }}
  .q-item {{ margin-bottom: 6px; break-inside: avoid; }}
  .q-num {{ color: #1e3a8a; font-weight: bold; }}
  .fig-center {{ text-align: center; margin: 6px 0; }}
  .opts-4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 2px 10px; margin-top: 4px; }}
  .opts-2 {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 2px 14px; margin-top: 4px; }}
  .opts-1 {{ display: block; margin-top: 4px; }}
  .tf-row {{ margin: 3px 0 2px 14px; }}
  .sub-bullet {{ margin: 1.5px 0 1.5px 18px; }}
  .ans-row {{ text-align: right; margin-top: 3px; font-size: 10pt; }}
  .ans-boxes i {{ display: inline-block; width: 18px; height: 18px; border: 1px solid #111; vertical-align: middle; margin-left: 2px; }}
  table.freq-tbl {{ border-collapse: collapse; margin: 4px auto; font-size: 10.5pt; width: 82%; }}
  table.freq-tbl th, table.freq-tbl td {{ border: 1px solid #334155; padding: 4px 10px; text-align: center; }}
  table.freq-tbl th {{ text-align: left; font-weight: normal; white-space: nowrap; background: #f8fafc; }}
  table.bxd-tbl {{ border-collapse: collapse; margin: 6px auto; font-size: 11pt; width: 72%; border: none; }}
  table.bxd-tbl th, table.bxd-tbl td {{ border: none; padding: 5px 8px; text-align: center; min-width: 24px; }}
  table.bxd-tbl th {{ border-right: 1.2px solid #111; font-weight: normal; width: 52px; }}
  table.bxd-tbl tr:first-child th, table.bxd-tbl tr:first-child td {{ border-bottom: 1.2px solid #111; }}
  p {{ margin: 2.5px 0; }}
  .end-mark {{ text-align: center; font-weight: bold; letter-spacing: 2px; margin: 10px 0 0; page-break-before: avoid; break-before: avoid; }}
  .page-break {{ page-break-before: always; }}
  .sol-ins {{ font-style: italic; color: #334155; font-size: 10pt; margin: 2px 0 3px 10px; }}
  .sol-step {{ font-size: 10pt; margin: 1.5px 0 1.5px 14px; }}
  h2.ans-h2 {{ font-size: 13pt; text-align: center; border-bottom: 1.5px solid #1e3a8a; padding-bottom: 4px; color: #1e3a8a; margin: 0 0 8px; }}
  h3 {{ font-size: 11pt; margin: 10px 0 4px; color: #1e3a8a; }}
  .katex {{ font-size: 1.0em !important; }}
  .katex-display {{ margin: 5px 0; }}
  code {{ background: #f1f5f9; padding: 0 4px; border-radius: 2px; font-size: 9.5pt; }}
</style>
</head>
<body>
  <div class="exam-header">
    <div class="hdr-left">
      <div><strong>{html.escape(org_line_1)}</strong></div>
      <div><strong>{html.escape(org_line_2)}</strong></div>
      <div class="hdr-rule"></div>
      <div><em>(Đề thi gồm {total_q} câu)</em></div>
    </div>
    <div class="hdr-right">
      <div><strong>{html.escape(title)}</strong></div>
      <div><strong>{html.escape(subtitle)}</strong></div>
      <div><em>{html.escape(duration_line)}</em></div>
      <div class="exam-code">Mã đề thi: {html.escape(exam_code)}</div>
    </div>
  </div>
  <div class="student-info">
    <div>Họ và tên thí sinh: .................................................................</div>
    <div>Số báo danh: ..............................</div>
  </div>
  {"".join(sections)}
  <div class="end-mark">— HẾT —</div>
  {ans_block}
</body>
</html>
"""


def find_headless_browser() -> str | None:
    """Locate Microsoft Edge or Chromium binary for headless PDF export."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge") or "",
        shutil.which("chromium") or "",
        shutil.which("google-chrome") or "",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def render_html_to_pdf(html_path: str | Path, pdf_path: str | Path, *, profile_dir: str | Path | None = None) -> bool:
    """Render an HTML file to PDF via headless Edge/Chromium. Returns True on success."""
    browser = find_headless_browser()
    if not browser:
        return False
    hp = Path(html_path).resolve()
    pp = Path(pdf_path).resolve()
    pp.parent.mkdir(parents=True, exist_ok=True)
    if pp.exists():
        pp.unlink()
    args = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--virtual-time-budget=12000",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pp}",
        hp.as_uri(),
    ]
    if profile_dir:
        args.insert(4, f"--user-data-dir={Path(profile_dir).resolve()}")
    res = subprocess.run(args, capture_output=True, text=True, timeout=60)
    return res.returncode == 0 and pp.exists() and pp.stat().st_size > 1000
