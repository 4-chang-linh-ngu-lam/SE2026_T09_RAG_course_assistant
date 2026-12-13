"""Compile a golden THPT exam with the real XeLaTeX and report every artifact.

Run inside the LaTeX worker image (it has TeX Live and the fonts the templates use):

    docker compose run --rm --no-deps learning-latex-worker \
        python -m app.modules.exam_export.smoke /tmp/lumi-smoke

The golden exam covers what AI-generated and teacher-written questions contain:
Vietnamese diacritics, fractions, roots, systems (cases), sign/variation tables
(array with nearrow/searrow), vectors and angles, mhchem equations with reaction
conditions, units, percentages, a data table block, a figure (graphicx), a question group, all four
THPT 2025 parts and two shuffled forms. Exit status 0 only when every artifact
compiles, has pages, and the fonts have every glyph (no blank characters).
"""

from __future__ import annotations

import json
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

from app.modules.exam_export.compiler import LatexCompiler, XeLaTeXCompiler
from app.modules.exam_export.shuffler import generate_exam_forms
from app.modules.exam_export.tex_builder import build_export_tex_bundle

FIGURE_NAME = "fig-0123456789abcdef.png"


def _figure_png(width: int = 240, height: int = 140) -> bytes:
    """A small real PNG (axes + a rising line), built without image libraries."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            on_axis = x == 10 or y == height - 10
            on_line = abs((height - 10 - y) - (x - 10) * (height - 20) // (width - 20)) <= 1
            row += bytes([0, 0, 0]) if on_axis or on_line else bytes([255, 255, 255])
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


ARTIFACTS = ["exam_pdfs", "answer_table_pdf", "solutions_pdf", "bubble_sheet_pdf", "matrix_pdf"]

_SOURCE = {
    "documentTitle": "SGK Toán 10 — Kết nối tri thức",
    "locator": "Trang 12",
    "pageNumber": 12,
    "quotes": [{"quote": "Hàm số $y=ax^2+bx+c$ với $a>0$ nghịch biến trên $\\left(-\\infty;-\\dfrac{b}{2a}\\right)$.",
                "pageNumber": 12}],
}

GOLDEN_SETTINGS: dict[str, Any] = {
    "title": "Đề kiểm tra mẫu",
    "exam_format": "THPT_2025",
    "paper_header": {
        "department_name": "SỞ GIÁO DỤC VÀ ĐÀO TẠO HÀ NỘI",
        "school_name": "TRƯỜNG THPT NGUYỄN TRÃI",
        "exam_title": "ĐỀ KIỂM TRA CUỐI HỌC KỲ I",
        "academic_year": "2025 - 2026",
        "subject_name": "Toán – Hóa học (đề tổng hợp)",
        "duration_minutes": 90,
        "paper_note": "Cho nguyên tử khối: H = 1; C = 12; O = 16; Na = 23; Cl = 35,5.",
    },
    "sections": [
        {"key": "PART_1", "title": "PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn.",
         "item_type": "single_choice", "points_per_item": 0.25, "shuffle_items": True, "shuffle_options": True},
        {"key": "PART_2", "title": "PHẦN II. Câu trắc nghiệm đúng sai.",
         "item_type": "true_false", "points_per_item": 1.0, "shuffle_items": True, "shuffle_options": False},
        {"key": "PART_3", "title": "PHẦN III. Câu trắc nghiệm trả lời ngắn.",
         "item_type": "short_answer", "points_per_item": 0.5, "shuffle_items": True, "shuffle_options": False},
        {"key": "PART_4", "title": "PHẦN IV. Tự luận.",
         "item_type": "short_essay", "points_per_item": 1.5, "shuffle_items": False, "shuffle_options": False},
    ],
    "question_groups": [
        {"id": "grp-fn", "section_key": "PART_1", "title": "Sử dụng dữ kiện sau cho Câu 1 và Câu 2:",
         "stimulus": ("Cho hàm số $y=f(x)$ có bảng biến thiên: "
                      "$\\begin{array}{c|ccccc} x & -\\infty & & 1 & & +\\infty \\\\ \\hline "
                      "y & +\\infty & \\searrow & -2 & \\nearrow & +\\infty \\end{array}$"),
         "source_ref": _SOURCE},
    ],
    "scoring_rules": {"true_false_mode": "tiered_2025"},
    "matrix_snapshot": [
        {"topic": "Hàm số bậc hai", "section_key": "PART_1", "cognitive_level": "biet", "count": 2, "points": 0.5},
        {"topic": "Vectơ", "section_key": "PART_1", "cognitive_level": "hieu", "count": 2, "points": 0.5},
        {"topic": "Phản ứng hóa học", "section_key": "PART_2", "cognitive_level": "hieu", "count": 1, "points": 1.0},
        {"topic": "Hệ phương trình", "section_key": "PART_3", "cognitive_level": "van_dung", "count": 2, "points": 1.0},
        {"topic": "Tổng hợp", "section_key": "PART_4", "cognitive_level": "van_dung", "count": 1, "points": 1.5},
    ],
}


def _choice(qid: str, prompt: str, options: list[str], key: int, **extra: Any) -> dict[str, Any]:
    return {"id": qid, "type": "single_choice", "section_key": "PART_1", "prompt": prompt, "points": 0.25,
            "options": [{"id": f"{qid}-o{i}", "text": text} for i, text in enumerate(options)],
            "key": f"{qid}-o{key}", **extra}


GOLDEN_QUESTIONS: list[dict[str, Any]] = [
    _choice("g-p1-1", "Giá trị nhỏ nhất của hàm số trên $\\mathbb{R}$ bằng bao nhiêu?",
            ["$-2$", "$1$", "$+\\infty$", "$0$"], 0, group_id="grp-fn", cognitive_level="biet",
            topic="Hàm số bậc hai", explanation="Từ bảng biến thiên, $\\min\\limits_{\\mathbb{R}} f(x)=f(1)=-2$.",
            source=_SOURCE),
    _choice("g-p1-2", "Hàm số đồng biến trên khoảng nào?",
            ["$(1;+\\infty)$", "$(-\\infty;1)$", "$(-2;+\\infty)$", "$\\mathbb{R}$"], 0, group_id="grp-fn",
            cognitive_level="biet", topic="Hàm số bậc hai", explanation="Mũi tên $\\nearrow$ trên $(1;+\\infty)$."),
    _choice("g-p1-3", "Cho tam giác đều $ABC$ cạnh $a$. Tích vô hướng "
                      "$\\overrightarrow{AB}\\cdot\\overrightarrow{AC}$ bằng",
            ["$\\dfrac{a^2}{2}$", "$a^2$", "$\\dfrac{a^2\\sqrt{3}}{2}$", "$0$"], 0, cognitive_level="hieu",
            topic="Vectơ", explanation="$\\overrightarrow{AB}\\cdot\\overrightarrow{AC}=a\\cdot a\\cdot\\cos 60^\\circ"
                                      "=\\dfrac{a^2}{2}$; góc $\\widehat{BAC}=60^\\circ$."),
    _choice("g-p1-4", "Nghiệm của bất phương trình $\\dfrac{x-1}{x+2}\\ge 0$ là",
            ["$x\\in(-\\infty;-2)\\cup[1;+\\infty)$", "$x\\in[-2;1]$", "$x\\ge 1$",
             "$x\\in(-2;1]$"], 0, cognitive_level="hieu", topic="Vectơ",
            explanation="Lập bảng xét dấu: biểu thức $\\ge 0$ khi $x<-2$ hoặc $x\\ge 1$."),
    {"id": "g-p2-1", "type": "true_false", "section_key": "PART_2", "cognitive_level": "hieu",
     "topic": "Phản ứng hóa học", "points": 1.0,
     "prompt": ("Cho phản ứng $\\ce{2KClO3 ->[\\mathrm{MnO_2},\\ t^\\circ] 2KCl + 3O2 ^}$ và "
                "$\\ce{Fe^{3+} + 3OH- -> Fe(OH)3 v}$. Xét các phát biểu:"),
     "statements": [
         {"id": "s1", "text": "$\\ce{MnO2}$ là chất xúc tác, hiệu suất $100\\%$ không bắt buộc."},
         {"id": "s2", "text": "Nhiệt phân $2$ mol $\\ce{KClO3}$ thu được $3$ mol khí $\\ce{O2}$."},
         {"id": "s3", "text": "Kết tủa $\\ce{Fe(OH)3}$ có màu trắng xanh."},
         {"id": "s4", "text": "Phản ứng $\\overset{t^\\circ}{\\longrightarrow}$ là phản ứng oxi hóa – khử."},
     ],
     "key": {"s1": True, "s2": True, "s3": False, "s4": True},
     "explanation": "$\\ce{Fe(OH)3}$ màu nâu đỏ; Cl giảm từ $+5$ xuống $-1$, O tăng từ $-2$ lên $0$."},
    {"id": "g-p3-1", "type": "short_answer", "section_key": "PART_3", "cognitive_level": "van_dung",
     "topic": "Hệ phương trình", "answer_format": "thpt_4char_numeric", "points": 0.5,
     "prompt": "Biết hệ $\\begin{cases} x+y=5 \\\\ 2x-y=1 \\end{cases}$ có nghiệm $(x;y)$. Tính $x\\cdot y$.",
     "key": "6", "explanation": "Cộng hai phương trình: $3x=6\\Rightarrow x=2$, $y=3$, nên $xy=6$."},
    {"id": "g-p3-2", "type": "short_answer", "section_key": "PART_3", "cognitive_level": "van_dung",
     "topic": "Hệ phương trình", "answer_format": "thpt_4char_numeric", "points": 0.5,
     "prompt": ("Hòa tan $5,85$ g $\\ce{NaCl}$ vào nước được $500$ mL dung dịch. Tính nồng độ mol "
                "$C_M$ (mol/L), làm tròn đến hàng phần mười."),
     "key": "0,2", "explanation": "$n=\\dfrac{5,85}{58,5}=0,1$ mol; $C_M=\\dfrac{0,1}{0,5}=0,2$ M."},
    {"id": "g-p4-1", "type": "short_essay", "section_key": "PART_4", "cognitive_level": "van_dung",
     "topic": "Tổng hợp", "points": 1.5,
     "prompt": ("Một vật chuyển động với vận tốc $v(t)=3t^2-2t$ (m/s). Dựa vào bảng số liệu, tính quãng "
                "đường vật đi được từ $t=0$ đến $t=2$ giây: $S=\\displaystyle\\int_0^2 v(t)\\,dt$."),
     "rubric": "$0,5$ điểm lập tích phân; $0,5$ điểm tính nguyên hàm $t^3-t^2$; $0,5$ điểm kết luận $S=4$ m.",
     "blocks": [{"kind": "table", "caption": "Bảng vận tốc", "headers": ["$t$ (s)", "$0$", "$1$", "$2$"],
                 "rows": [["$v$ (m/s)", "$0$", "$1$", "$8$"]]},
                {"kind": "image", "caption": "Hình 1. Đồ thị vận tốc $v(t)$", "asset": FIGURE_NAME}]},
]


def golden_snapshot() -> dict[str, Any]:
    return {"settings": json.loads(json.dumps(GOLDEN_SETTINGS)),
            "questions": json.loads(json.dumps(GOLDEN_QUESTIONS))}


def run_smoke(out_dir: Path | None = None, *, compiler: LatexCompiler | None = None,
              timeout_seconds: float = 120.0) -> dict[str, Any]:
    """Build and compile every artifact of the golden exam; write PDFs/.tex when ``out_dir`` is set."""
    active: LatexCompiler = compiler or XeLaTeXCompiler()
    snapshot = golden_snapshot()
    forms = generate_exam_forms(snapshot, form_codes=["101", "102"], seed=2025)
    bundle = build_export_tex_bundle(forms, snapshot, audience_mode="TEACHER_FULL", artifacts=ARTIFACTS)
    assets = {FIGURE_NAME: _figure_png()}
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / FIGURE_NAME).write_bytes(assets[FIGURE_NAME])
    report: dict[str, Any] = {"ok": True, "artifacts": {}}
    for name, tex in sorted(bundle.items()):
        result = active.compile_tex(name, tex, timeout_seconds=timeout_seconds, assets=assets)
        entry = {"ok": result.ok and result.page_count > 0, "pages": result.page_count,
                 "errors": result.errors}
        if not entry["ok"]:
            entry["log_tail"] = result.log_excerpt[-1500:]
            report["ok"] = False
        report["artifacts"][name] = entry
        if out_dir is not None:
            (out_dir / name).write_text(tex, encoding="utf-8")
            if result.pdf_bytes:
                (out_dir / name.replace(".tex", ".pdf")).write_bytes(result.pdf_bytes)
    return report


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1]) if len(argv) > 1 else None
    report = run_smoke(out_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
