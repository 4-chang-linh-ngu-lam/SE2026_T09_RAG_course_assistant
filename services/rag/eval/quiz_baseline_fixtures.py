"""Curated Toán / Lý / Hóa baseline fixtures for offline & live quiz evaluation."""

from __future__ import annotations

NUMERIC_CASES: list[dict] = [
    {
        "id": "math-frac",
        "subject": "Toán",
        "expr": r"\frac{1}{2}",
        "expected": 0.5,
        "support_text": "Hệ số góc bằng 0,5.",
        "item_text": r"Tính được hệ số góc bằng $\frac{1}{2}$.",
        "should_support": True,
    },
    {
        "id": "math-dfrac-neg",
        "subject": "Toán",
        "expr": r"\dfrac{-3}{4}",
        "expected": -0.75,
        "support_text": "Nghiệm của phương trình là -0,75.",
        "item_text": r"Phương trình có nghiệm là $\dfrac{-3}{4}$.",
        "should_support": True,
    },
    {
        "id": "math-sqrt-implicit",
        "subject": "Toán",
        "expr": r"2\sqrt{3}",
        "expected": 2.0 * (3.0**0.5),
        "support_text": r"Độ dài đường cao bằng $2\sqrt{3}$ cm.",
        "item_text": r"Độ dài bằng $2\sqrt{3}$ cm.",
        "should_support": True,
    },
    {
        "id": "math-cuberoot",
        "subject": "Toán",
        "expr": r"\sqrt[3]{27}",
        "expected": 3.0,
        "support_text": "Cạnh hình lập phương bằng 3 cm.",
        "item_text": r"Độ dài cạnh bằng $\sqrt[3]{27}$ cm.",
        "should_support": True,
    },
    {
        "id": "phys-pi",
        "subject": "Vật lí",
        "expr": r"2\pi",
        "expected": 6.283185307179586,
        "support_text": r"Giá trị bằng $2\pi$ rad/s.",
        "item_text": r"Tần số góc bằng $2\pi$ rad/s.",
        "should_support": True,
    },
    {
        "id": "chem-percent",
        "subject": "Hóa học",
        "expr": r"15\%",
        "expected": 0.15,
        "support_text": "Nồng độ phần trăm dung dịch là 0,15.",
        "item_text": r"Nồng độ bằng $15\%$.",
        "should_support": True,
    },
    {
        "id": "chem-unsupported-frac",
        "subject": "Hóa học",
        "expr": r"\frac{3}{5}",
        "expected": 0.6,
        "support_text": "Hòa tan 0,2 mol HCl vào nước dư.",
        "item_text": r"Số mol tham gia là $\frac{3}{5}$ mol.",
        "should_support": False,
    },
]

REFERENCE_LINT_CASES: list[dict] = [
    {
        "id": "reject-numbered-figure-no-attach",
        "text": "Dựa vào Hình 5.3, hãy tính độ dài đoạn thẳng AB.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": "missing_visual_reference",
    },
    {
        "id": "reject-numbered-figure-even-with-attach",
        "text": "Từ Hình 5.3 trong sách giáo khoa, chọn phát biểu đúng.",
        "has_table": True,
        "has_figure": True,
        "expect_issue": "missing_visual_reference",
    },
    {
        "id": "reject-numbered-table-even-with-attach",
        "text": "Theo Bảng 2.1, giá trị pH của dung dịch kiềm mạnh là bao nhiêu?",
        "has_table": True,
        "has_figure": True,
        "expect_issue": "missing_document_context",
    },
    {
        "id": "reject-short-numbered-table",
        "text": "Dựa vào Bảng 2, hãy cho biết nhiệt độ nóng chảy của sắt.",
        "has_table": True,
        "has_figure": False,
        "expect_issue": "missing_document_context",
    },
    {
        "id": "reject-nhu-hinh-ve-unattached",
        "text": "Cho mạch điện như hình vẽ, biết U = 12 V và R = 4 Ôm.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": "missing_visual_reference",
    },
    {
        "id": "reject-equation-number",
        "text": "Thay kết quả vào Phương trình (1.2) để tính vận tốc tức thời.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": "unresolved_equation_number",
    },
    {
        "id": "reject-bang-sau-without-table",
        "text": "Dựa vào bảng sau để tính tổng số mol khí thu được.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": "missing_document_context",
    },
    {
        "id": "reject-hinh-sau-without-figure",
        "text": "Quan sát hình sau và xác định chiều dòng điện cảm ứng.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": "missing_visual_reference",
    },
    {
        "id": "allow-shape-edges",
        "text": "Cho hình 4 cạnh đều có chu vi bằng 20 cm.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-3d-shape",
        "text": "Xét hình 3 chiều dạng khối lập phương có cạnh bằng 5 cm.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-table-columns",
        "text": "Thiết lập bảng 3 cột để thống kê số mol ban đầu, phản ứng và cân bằng.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-parallelogram-simile",
        "text": "Hai vec-tơ cộng theo quy tắc giống như hình bình hành có cạnh kề bằng 3 và 4.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-virtual-image",
        "text": "Thấu kính phân kì luôn cho ảnh ảo nhỏ hơn vật.",
        "has_table": False,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-bang-sau-with-table",
        "text": "Dựa vào bảng sau để xác định chất nào có nhiệt độ sôi cao nhất.",
        "has_table": True,
        "has_figure": False,
        "expect_issue": None,
    },
    {
        "id": "allow-hinh-sau-with-figure",
        "text": "Quan sát hình sau và xác định chiều lực Lorentz.",
        "has_table": False,
        "has_figure": True,
        "expect_issue": None,
    },
]

FACT_GATE_CASES: list[dict] = [
    {
        "id": "fact-table-dropped-without-block",
        "statement": "Bảng sau thống kê khối lượng mol của các kim loại kiềm.",
        "quote": "Khối lượng mol của kim loại kiềm tăng dần từ Li đến Cs.",
        "with_table": False,
        "with_figure": False,
        "expect_kept": False,
    },
    {
        "id": "fact-table-kept-with-block",
        "statement": "Bảng sau thống kê khối lượng mol của các kim loại kiềm.",
        "quote": "| Kim loại | Khối lượng mol |\n|---|---|\n| Li | 7 |\n| Na | 23 |",
        "with_table": True,
        "with_figure": False,
        "expect_kept": True,
    },
    {
        "id": "fact-figure-dropped-without-ref",
        "statement": "Hình sau minh họa đồ thị động năng theo thời gian.",
        "quote": "Đồ thị động năng biến thiên tuần hoàn với chu kỳ bằng một nửa chu kỳ dao động.",
        "with_table": False,
        "with_figure": False,
        "expect_kept": False,
    },
    {
        "id": "fact-figure-kept-with-ref",
        "statement": "Hình sau minh họa đồ thị động năng theo thời gian.",
        "quote": "Đồ thị động năng biến thiên tuần hoàn với chu kỳ bằng một nửa chu kỳ dao động.",
        "with_table": False,
        "with_figure": True,
        "expect_kept": True,
    },
    {
        "id": "fact-numbered-figure-always-dropped",
        "statement": "Hình 2.4 minh họa mạch điện xoay chiều RLC nối tiếp.",
        "quote": "Mạch điện xoay chiều RLC nối tiếp gồm điện trở, cuộn cảm và tụ điện.",
        "with_table": False,
        "with_figure": True,
        "expect_kept": False,
    },
]

WAVE2_QUALITY_CASES: list[dict] = [
    {
        "id": "equiv-latex-vs-decimal",
        "kind": "equiv_options",
        "options": [r"$\frac{1}{2}$", "0,5", "$2$", "$-1$"],
        "expect": True,
    },
    {
        "id": "equiv-percent-vs-decimal",
        "kind": "equiv_options",
        "options": [r"$15\%$", "0,15", "$0,25$", "$1$"],
        "expect": True,
    },
    {
        "id": "equiv-unit-mismatch-safe",
        "kind": "equiv_options",
        "options": ["60 km/h", "60 m/s", "30 km/h", "12 km/h"],
        "expect": False,
    },
    {
        "id": "equiv-algebraic-safe",
        "kind": "equiv_options",
        "options": ["$2x + 1$", "$2x - 1$", "$2S$", "$2$"],
        "expect": False,
    },
    {
        "id": "tf-trivial-negation-caught",
        "kind": "tf_negation",
        "statements": [
            {"text": "Động lượng của hệ kín luôn được bảo toàn.", "truth": True},
            {"text": "Động lượng của hệ kín không luôn được bảo toàn.", "truth": False},
            {"text": "Xung lượng lực bằng độ biến thiên động lượng.", "truth": True},
            {"text": "Động lượng là đại lượng vô hướng dương.", "truth": False},
        ],
        "expect": True,
    },
    {
        "id": "tf-diverse-perturbations-safe",
        "kind": "tf_negation",
        "statements": [
            {"text": "Vận tốc bằng quãng đường chia thời gian.", "truth": True},
            {"text": "Xe đi 120 km trong 2 giờ có vận tốc 60 km/h.", "truth": True},
            {"text": "Vận tốc bằng quãng đường nhân thời gian.", "truth": False},
            {"text": "Xe đi 120 km trong 2 giờ có vận tốc 40 km/h.", "truth": False},
        ],
        "expect": False,
    },
    {
        "id": "essay-rubric-copy-flagged",
        "kind": "essay_copy",
        "item": {
            "type": "short_essay",
            "stem": "Trình bày định luật bảo toàn khối lượng và viết biểu thức minh họa.",
            "rubric": "Tổng khối lượng các chất sản phẩm bằng tổng khối lượng các chất tham gia phản ứng.",
            "model_answer": "Tổng khối lượng các chất sản phẩm bằng tổng khối lượng các chất tham gia phản ứng.",
        },
        "expect_flag": True,
    },
    {
        "id": "essay-rubric-distinct-safe",
        "kind": "essay_copy",
        "item": {
            "type": "short_essay",
            "stem": "Giải thích hiện tượng vật nóng dần lên hoặc nguội đi theo định luật Newton.",
            "rubric": "- Nêu được định luật truyền nhiệt.\n- Chỉ ra chiều cân bằng nhiệt với môi trường.",
            "model_answer": "Vật trao đổi nhiệt với môi trường cho tới khi nhiệt độ xấp xỉ nhiệt độ phòng.",
        },
        "expect_flag": False,
    },
]

WAVE3_VISUAL_CASES: list[dict] = [
    {
        "id": "math-poly3-extrema",
        "kind": "math",
        "spec": {"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}},
        "expect_extrema": 2,
        "expect_asymptotes": 0,
    },
    {
        "id": "math-poly4-even",
        "kind": "math",
        "spec": {"function": {"class": "poly4_even", "expr": "x^4 - 2*x^2 + 1"}},
        "expect_extrema": 3,
        "expect_asymptotes": 0,
    },
    {
        "id": "math-rat11-asymptotes",
        "kind": "math",
        "spec": {"function": {"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}},
        "expect_extrema": 0,
        "expect_asymptotes": 2,
    },
    {
        "id": "math-rat21-oblique",
        "kind": "math",
        "spec": {"function": {"class": "rat_21", "expr": "(x^2 + 1)/(x - 1)"}},
        "expect_extrema": 2,
        "expect_asymptotes": 2,
    },
    {
        "id": "chem-lactic-acid-dict",
        "kind": "chem",
        "spec": {"dict_id": "chem:lactic_acid", "expected_formula": "C3H6O3"},
        "expect_formula": "C3H6O3",
    },
    {
        "id": "chem-ethanol-linear-smiles",
        "kind": "chem",
        "spec": {"smiles": "CCO", "expected_formula": "C2H6O"},
        "expect_formula": "C2H6O",
    },
    {
        "id": "math-nested-pow-dos-rejected",
        "kind": "math_reject",
        "spec": {"function": {"class": "poly3", "expr": "(((x+1)^4)^4)^4"}},
    },
    {
        "id": "contract-unhashable-dmarks-rejected",
        "kind": "contract_unhashable",
    },
    {
        "id": "chem-chlorobenzene-ring-smiles",
        "kind": "chem",
        "spec": {"smiles": "Clc1ccccc1", "expected_formula": "C6H5Cl"},
        "expect_formula": "C6H5Cl",
    },
    {
        "id": "chem-neopentane-non-overlap",
        "kind": "chem_layout",
        "spec": {"smiles": "CC(C)(C)C", "expected_formula": "C5H12"},
        "expect_formula": "C5H12",
        "min_dist": 0.85,
    },
    {
        "id": "chem-valence-overflow-rejected",
        "kind": "chem_reject",
        "spec": {"smiles": "CC(C)(C)(C)C"},
    },
    {
        "id": "chem-student-no-name-formula-alt-leak",
        "kind": "chem_student_leak",
        "spec": {"dict_id": "chem:acetic_acid"},
        "forbidden_terms": ["axetic", "c2h4o2"],
    },
    {
        "id": "chem-expanded-lactic-acid",
        "kind": "chem_expanded",
        "spec": {"dict_id": "chem:lactic_acid", "style": "expanded", "expected_formula": "C3H6O3"},
        "expect_formula": "C3H6O3",
        "expect_total_atoms": 12,
        "expect_bonds": 11,
        "min_dist": 0.40,
    },
    {
        "id": "chem-facts-style-and-aromatic-parity",
        "kind": "chem_facts_parity",
        "dict_id": "chem:benzene",
        "smiles_ring": "Clc1ccccc1",
        "expect_pi": 3,
        "expect_rings": 1,
        "expect_k": 4,
    },
    {
        "id": "visual-answer-check-extended",
        "kind": "visual_answer_check",
    },
    {
        "id": "visual-two-phase-plan-and-readability",
        "kind": "visual_two_phase_plan",
    },
    {
        "id": "visual-mode-blueprint-and-priority",
        "kind": "visual_mode_blueprint",
    },
]

LIVE_SUBJECT_RECORDS: list[dict] = [
    {
        "id": "live-math-1",
        "source_id": "sgk-toan-10",
        "document_version_id": "sgk-toan-10",
        "page": 12,
        "section_path": ["Toán 10", "Hàm số bậc hai"],
        "text": (
            "Hàm số bậc hai có dạng $y = ax^2 + bx + c$ với $a \\neq 0$. "
            "Đồ thị là một parabol có đỉnh $I\\left(-\\frac{b}{2a}; -\\frac{\\Delta}{4a}\\right)$ "
            "và trục đối xứng là đường thẳng $x = -\\frac{b}{2a}$. "
            "Khi $a > 0$, bề lõm của parabol quay lên trên."
        ),
    },
    {
        "id": "live-phys-1",
        "source_id": "sgk-vat-li-11",
        "document_version_id": "sgk-vat-li-11",
        "page": 25,
        "section_path": ["Vật lí 11", "Dao động điều hòa"],
        "text": (
            "Con lắc lò xo gồm vật nặng khối lượng $m$ gắn vào lò xo có độ cứng $k$. "
            "Tần số góc dao động tự do được tính bằng $\\omega = \\sqrt{\\frac{k}{m}}$ (rad/s). "
            "Chu kỳ dao động $T = 2\\pi\\sqrt{\\frac{m}{k}}$ không phụ thuộc vào biên độ dao động."
        ),
    },
    {
        "id": "live-chem-1",
        "source_id": "sgk-hoa-11",
        "document_version_id": "sgk-hoa-11",
        "page": 40,
        "section_path": ["Hóa học 11", "Cân bằng hóa học"],
        "text": (
            "Theo nguyên lí chuyển dịch cân bằng Le Chatelier, khi tăng áp suất của hệ cân bằng ở thể khí, "
            "cân bằng chuyển dịch theo chiều làm giảm số mol khí. "
            "Trong phản ứng tổng hợp amoniac $N_2(g) + 3H_2(g) \\rightleftharpoons 2NH_3(g)$ có $\\Delta H < 0$, "
            "việc tăng áp suất làm tăng hiệu suất tạo thành $NH_3$."
        ),
    },
]
