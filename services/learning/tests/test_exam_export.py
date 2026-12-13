import io
import zipfile
from uuid import UUID, uuid4

from conftest import INTERNAL, assessment_settings, publish_assessment, start_attempt
from pypdf import PdfReader, PdfWriter

from app.integrations.document_client import ActiveGrant
from app.modules.bank.grading_engine import grade_question, strip_answer_keys
from app.modules.exam_export.compiler import (
    CompileResult,
    build_tex_source_zip,
    parse_tex_log_errors,
)
from app.modules.exam_export.latex_sanitizer import (
    LatexSanitizationError,
    lint_question_latex,
    sanitize_rich_text,
)
from app.modules.exam_export.models import ExamExportJob
from app.modules.exam_export.service import process_next_export_job
from app.modules.exam_export.shuffler import (
    build_forms_manifest,
    detect_position_dependent_option,
    generate_exam_forms,
)
from app.modules.exam_export.tex_builder import build_export_tex_bundle, choose_option_columns
from app.storage.blob_store import LocalFsBlobStore


def _minimal_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class FakeLatexCompiler:
    def __init__(self, *, fail_filename: str | None = None, error_line_offset: int = 2):
        self.calls: list[tuple[str, str]] = []
        self.fail_filename = fail_filename
        self.error_line_offset = error_line_offset
        self.pdf_bytes = _minimal_pdf_bytes()

    def compile_tex(self, filename: str, tex_source: str, *, timeout_seconds: float = 30.0):
        self.calls.append((filename, tex_source))
        if self.fail_filename and filename == self.fail_filename:
            marker_idx = 0
            for i, line in enumerate(tex_source.splitlines(), start=1):
                if line.startswith("% LUMI_Q_START:"):
                    marker_idx = i
                    break
            bad_line = marker_idx + self.error_line_offset if marker_idx else 10
            log = (
                "! Undefined control sequence.\n"
                f"l.{bad_line} \\badmacro{{x}}\n"
            )
            return CompileResult(
                ok=False,
                errors=parse_tex_log_errors(tex_source, log),
                log_excerpt=log,
            )
        return CompileResult(ok=True, pdf_bytes=self.pdf_bytes, page_count=1)


def _thpt_sample_payload(world, *, with_teacher_library: bool = False):
    doc_id = world.document.grant.document_id
    ver_id = world.document.grant.document_version_id
    src_id = world.document.grant.source_id

    shared_source = {
        "documentId": str(doc_id),
        "documentVersionId": str(ver_id),
        "source_id": src_id,
        "documentTitle": "SGK Hoa 10",
        "versionNumber": 1,
        "pageNumber": 12,
        "locator": "Trang 12",
        "access_scope": "CLASS_GRANT",
        "quotes": [{"quote": "Phan tu nuoc gom 2 nguyen tu H va 1 nguyen tu O.", "pageNumber": 12}],
    }
    library_source = None
    if with_teacher_library and world.document.library_grant is not None:
        lib = world.document.library_grant
        library_source = {
            "documentId": str(lib.document_id),
            "documentVersionId": str(lib.document_version_id),
            "source_id": lib.source_id,
            "documentTitle": "Tai lieu mat thu vien GV",
            "versionNumber": 1,
            "pageNumber": 45,
            "locator": "Trang 45",
            "access_scope": "TEACHER_LIBRARY",
            "quotes": [{"quote": "Trich doan bi mat chi GV biet.", "pageNumber": 45}],
        }

    settings = assessment_settings(
        title="Đề thi thử THPT 2025",
        topic="Hóa học 10",
        code="HOA10-THPT",
        exam_format="THPT_2025",
        paper_header={
            "department_name": "SỞ GD&ĐT HÀ NỘI",
            "school_name": "TRƯỜNG THPT CHU VĂN AN",
            "exam_title": "ĐỀ KIỂM TRA CUỐI KỲ I",
            "academic_year": "2025 - 2026",
            "subject_name": "Hóa học 10",
            "duration_minutes": 50,
            "paper_note": "Cho H = 1, O = 16, C = 12.",
        },
        sections=[
            {
                "key": "PART_1",
                "title": "PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn.",
                "item_type": "single_choice",
                "points_per_item": 0.25,
                "shuffle_items": True,
                "shuffle_options": True,
            },
            {
                "key": "PART_2",
                "title": "PHẦN II. Câu trắc nghiệm đúng sai.",
                "item_type": "true_false",
                "points_per_item": 1.0,
                "shuffle_items": True,
                "shuffle_options": False,
            },
            {
                "key": "PART_3",
                "title": "PHẦN III. Câu trắc nghiệm trả lời ngắn.",
                "item_type": "short_answer",
                "points_per_item": 0.25,
                "shuffle_items": True,
                "shuffle_options": False,
            },
            {
                "key": "PART_4",
                "title": "PHẦN IV. Tự luận.",
                "item_type": "short_essay",
                "points_per_item": 1.0,
                "shuffle_items": False,
                "shuffle_options": False,
            },
        ],
        question_groups=[
            {
                "id": "grp-chem",
                "section_key": "PART_1",
                "title": "Sử dụng dữ kiện sau cho Câu 1 và Câu 2:",
                "stimulus": "Phản ứng đốt cháy hoàn toàn $\\ce{CH4 + 2O2 -> CO2 + 2H2O}$ tỏa nhiệt mạnh.",
                "source_ref": shared_source,
            }
        ],
        scoring_rules={"true_false_mode": "tiered_2025"},
    )

    questions = [
        {
            "id": "q-p1-1",
            "type": "single_choice",
            "section_key": "PART_1",
            "group_id": "grp-chem",
            "cognitive_level": "van_dung",
            "topic": "Phản ứng đốt cháy",
            "prompt": "Số mol $\\ce{CO2}$ thu được khi đốt 1 mol $\\ce{CH4}$ là bao nhiêu?",
            "points": 0.25,
            "options": [
                {"id": "o1", "text": "$1$"},
                {"id": "o2", "text": "$2$"},
                {"id": "o3", "text": "$3$"},
                {"id": "o4", "text": "$4$"},
            ],
            "key": "o1",
            "explanation": "Theo PTHH, tỉ lệ $\\ce{CH4} : \\ce{CO2} = 1 : 1$.",
            "source": shared_source,
        },
        {
            "id": "q-p1-2",
            "type": "single_choice",
            "section_key": "PART_1",
            "group_id": "grp-chem",
            "cognitive_level": "biet",
            "topic": "Phản ứng đốt cháy",
            "prompt": "Sản phẩm cháy của metan gồm khí nào?",
            "points": 0.25,
            "options": [
                {"id": "o1", "text": "$\\ce{CO2}$"},
                {"id": "o2", "text": "$\\ce{H2O}$"},
                {"id": "o3", "text": "Cả A và B đều đúng"},
                {"id": "o4", "text": "$\\ce{SO2}$"},
            ],
            "key": "o3",
            "explanation": "Đốt cháy hiđrocacbon tạo cả hai sản phẩm.",
            "source": library_source or shared_source,
        },
        {
            "id": "q-p2-1",
            "type": "true_false",
            "section_key": "PART_2",
            "cognitive_level": "hieu",
            "topic": "Cấu tạo nguyên tử",
            "prompt": "Xét phân tử nước $\\ce{H2O}$ với góc liên kết $\\approx 104,5^\\circ$:",
            "points": 1.0,
            "statements": [
                {"id": "s1", "text": "Oxi có số oxi hóa $-2$ trong $\\ce{H2O}$."},
                {"id": "s2", "text": "Hiđro có số oxi hóa $+1$."},
                {"id": "s3", "text": "Phân tử $\\ce{H2O}$ không phân cực."},
                {"id": "s4", "text": "Có liên kết hiđro giữa các phân tử nước."},
            ],
            "key": {"s1": True, "s2": True, "s3": False, "s4": True},
            "explanation": "Nước là phân tử phân cực có liên kết hiđro.",
            "source": shared_source,
        },
        {
            "id": "q-p3-1",
            "type": "short_answer",
            "section_key": "PART_3",
            "cognitive_level": "van_dung",
            "topic": "Tính toán mol",
            "answer_format": "thpt_4char_numeric",
            "prompt": "Biết biến thiên enthalpy chuẩn $\\Delta_r H^\\circ = -1,5$ kJ. Ghi giá trị này (làm tròn phần mười):",
            "points": 0.25,
            "key": "-1,5",
            "explanation": "Giá trị âm biểu thị phản ứng tỏa nhiệt: $-1,5$.",
        },
        {
            "id": "q-p4-1",
            "type": "short_essay",
            "section_key": "PART_4",
            "cognitive_level": "van_dung",
            "topic": "Tổng hợp hữu cơ",
            "prompt": "Trình bày các bước cân bằng PTHH bằng phương pháp thăng bằng electron.",
            "points": 1.0,
            "rubric": "0.5đ xác định số oxi hóa; 0.5đ cân bằng hệ số.",
            "blocks": [
                {
                    "kind": "table",
                    "caption": "Số liệu mẫu",
                    "headers": ["Chất", "M (g/mol)"],
                    "rows": [["$\\ce{H2O}$", "18"], ["$\\ce{CO2}$", "44"]],
                }
            ],
        },
    ]
    return settings, questions


def test_canonical_exam_ir_and_grading(world):
    settings, questions = _thpt_sample_payload(world)
    # Invalid 4-char Part III format rejected at review time
    bad_p3 = {**questions[3], "key": "12345"}
    created = world.call("POST", world.base + "/assessments", world.assisting, expected=201, json={}).json()
    path = f"{world.base}/assessments/{created['assessment_id']}"
    draft = world.call(
        "PUT",
        path + "/draft",
        world.assisting,
        json={"expected_revision": 1, "settings": settings, "questions": [bad_p3]},
    ).json()
    world.call(
        "POST",
        path + "/questions/q-p3-1/review",
        world.assisting,
        expected=422,
        json={"expected_revision": draft["revision"]},
    )

    # Full valid THPT_2025 publish & student attempt
    pub_path, _ = publish_assessment(world, settings=settings, questions=questions)
    attempt_path, _ = start_attempt(world, pub_path)
    attempt_view = world.call("GET", attempt_path, world.student).json()
    p4_public = next(q for q in attempt_view["questions"] if q["id"] == "q-p4-1")
    assert p4_public["section_key"] == "PART_4"
    assert "rubric" not in p4_public

    saved = world.call(
        "PUT",
        attempt_path + "/answers",
        world.student,
        json={
            "expected_revision": attempt_view["saved_revision"],
            "answers": {
                "q-p1-1": {"value": "o1"},
                "q-p1-2": {"value": "o3"},
                "q-p2-1": {"value": {"s1": True, "s2": True, "s3": True, "s4": False}},  # 2/4 -> 0.25
                "q-p3-1": {"value": "-1.5"},  # dot equivalent of "-1,5"
                "q-p4-1": {"value": "Bước 1 xác định số oxi hóa..."},
            },
        },
    ).json()
    assert saved["saved_revision"] == 1
    assert len(saved["saved_answers"]) == 5

    # Practice also validates thpt_4char_numeric and accepts short_essay
    pr_entry = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "THPT Practice", "topic": "Hóa học 10"},
    ).json()
    pr_path = f"{world.base}/practices/{pr_entry['practice_id']}"
    pr_draft = world.call(
        "PUT",
        pr_path + "/draft",
        world.primary,
        json={
            "expected_revision": int(pr_entry["revision"]),
            "questions": [
                {
                    "id": "pr-p3",
                    "type": "short_answer",
                    "prompt": "Đáp án số",
                    "expectedAnswer": "12345",
                    "answerFormat": "thpt_4char_numeric",
                },
                {
                    "id": "pr-p4",
                    "type": "short_essay",
                    "prompt": "Tự luận",
                    "rubric": "Đủ 2 ý.",
                },
            ],
        },
    ).json()
    pr_rev = int(pr_draft["revision"])
    world.call(
        "POST",
        pr_path + "/questions/pr-p3/review",
        world.primary,
        expected=422,
        json={"expected_revision": pr_rev, "approved": True},
    )
    pr_rev_ok = world.call(
        "POST",
        pr_path + "/questions/pr-p4/review",
        world.primary,
        json={"expected_revision": pr_rev, "approved": True},
    ).json()
    assert pr_rev_ok["editor"]["reviewedCount"] == 1

    # Direct grading checks: tiered 2025 TF, comma/dot Part III, manual short_essay
    tf_out = grade_question(
        questions[2],
        {"value": {"s1": True, "s2": True, "s3": True, "s4": False}},
        scoring_rules={"true_false_mode": "tiered_2025"},
        official=True,
    )
    assert tf_out.score == 0.25 and tf_out.requires_manual_grading is False
    p3_out = grade_question(
        {**questions[3], "expectedAnswer": questions[3]["key"]},
        {"value": "-1.5"},
        official=True,
    )
    assert p3_out.score == 0.25 and p3_out.is_correct is True
    p4_out = grade_question(questions[4], {"value": "Bài làm"}, official=True)
    assert p4_out.score is None and p4_out.requires_manual_grading is True
    assert "key" not in strip_answer_keys(questions[4])


def test_latex_sanitizer_allows_math_and_blocks_injection():
    valid = sanitize_rich_text(
        "Giá 50\\$ với phương trình $\\frac{x^2 + 1}{\\sqrt{2}}$ và $\\ce{H2SO4}$ & 10% #1 _ok",
        question_id="q1",
        field="prompt",
    )
    assert "\\frac{x^2 + 1}{\\sqrt{2}}" in valid
    assert "$\\ce{H2SO4}$ \\& 10\\% \\#1 \\_ok" in valid
    assert "50\\$" in valid

    for bad in (
        "Thiếu dấu $x + 1",
        "Injection $\\write18{rm -rf /}$",
        "Include $\\input{/etc/passwd}$",
        "Openin $\\openin1=/etc/passwd$",
        "Lua $\\directlua{os.exit()}$",
        "Def $\\def\\foo{bar}$",
        "Obfuscate $^^41$",
        "Unbalanced $\\left( x + 1$",
        "Env mismatch $\\begin{cases} x=1 \\end{matrix}$",
        "Percent $50%$",
        "Tab outside env $a & b$",
    ):
        try:
            sanitize_rich_text(bad, question_id="q-bad", field="prompt")
            raise AssertionError(f"Expected LatexSanitizationError for {bad!r}")
        except LatexSanitizationError:
            pass

    # Plain text escapes TeX commands cleanly
    assert lint_question_latex(
        {
            "id": "q1",
            "type": "single_choice",
            "prompt": "Chọn $\\frac{1}{2}$",
            "options": [{"id": "a", "text": "$\\ce{NaCl}$"}],
        }
    ) == []


def test_shuffler_determinism_locking_and_difficulty_sort(world):
    settings, questions = _thpt_sample_payload(world)
    snapshot = {"settings": settings, "questions": questions}

    forms_a = generate_exam_forms(snapshot, form_codes=["101", "102", "103", "104"], seed=2025)
    forms_b = generate_exam_forms(snapshot, form_codes=["101", "102", "103", "104"], seed=2025)
    assert build_forms_manifest(forms_a, seed=2025) == build_forms_manifest(forms_b, seed=2025)

    for form in forms_a:
        assert [s.key for s in form.sections] == ["PART_1", "PART_2", "PART_3", "PART_4"]
        # Grouped questions q-p1-1 and q-p1-2 share group_id -> header shown on first only
        p1_qs = form.sections[0].questions
        assert p1_qs[0].show_group_header is True
        assert p1_qs[1].show_group_header is False
        # Position-dependent option ("Cả A và B đều đúng") locked at C
        q2 = next(q for q in p1_qs if q.question_id == "q-p1-2")
        assert detect_position_dependent_option("Cả A và B đều đúng") is True
        assert q2.correct_key_display == "C"

    # Multi-question single choice option key balance & difficulty sorting
    extra_qs = [
        {
            "id": f"sc-{i}",
            "type": "single_choice",
            "section_key": "PART_1",
            "cognitive_level": ["van_dung", "hieu", "biet"][i % 3],
            "prompt": f"Câu {i}",
            "points": 0.25,
            "options": [
                {"id": "o1", "text": "$1$"},
                {"id": "o2", "text": "$2$"},
                {"id": "o3", "text": "$3$"},
                {"id": "o4", "text": "$4$"},
            ],
            "key": "o1",
        }
        for i in range(12)
    ]
    sorted_forms = generate_exam_forms(
        {"settings": settings, "questions": extra_qs},
        form_codes=["101"],
        seed=42,
        sort_by_difficulty=True,
    )
    levels = [q.cognitive_level for q in sorted_forms[0].sections[0].questions]
    assert levels == ["biet"] * 4 + ["hieu"] * 4 + ["van_dung"] * 4
    keys_hist = {k: sum(1 for q in sorted_forms[0].sections[0].questions if q.correct_key_display == k) for k in "ABCD"}
    assert keys_hist == {"A": 3, "B": 3, "C": 3, "D": 3}


def test_tex_builder_columns_markers_and_log_error_mapper(world):
    assert choose_option_columns(["1", "2", "3", "4"]) == 4
    assert (
        choose_option_columns(
            ["$\\frac{x^2+2x+1}{\\sqrt{x+3}}$", "$\\frac{3}{4}$", "Phương án có độ dài trung bình", "Dài hơn"]
        )
        == 2
    )
    assert choose_option_columns(["A" * 50, "B", "C", "D"]) == 1

    settings, questions = _thpt_sample_payload(world)
    forms = generate_exam_forms({"settings": settings, "questions": questions}, form_codes=["101", "102"], seed=99)
    bundle = build_export_tex_bundle(
        forms,
        {"settings": settings, "questions": questions},
        audience_mode="TEACHER_FULL",
        artifacts=[
            "exam_pdfs",
            "answer_table_pdf",
            "solutions_pdf",
            "bubble_sheet_pdf",
            "matrix_pdf",
        ],
    )
    assert {"De_101.tex", "De_102.tex", "Dap_an_tong_hop.tex", "Loi_giai_chi_tiet.tex", "Phieu_to_THPT_2025.tex", "Ma_tran_dac_ta.tex"} <= set(bundle)
    for tex in bundle.values():
        assert "\\VAR{" not in tex and "\\BLOCK{" not in tex
    assert "% LUMI_Q_START:q-p1-1" in bundle["De_101.tex"]
    assert "\\foreach \\sym [count=\\r from 0] in {-,{,},0,1" in bundle["Phieu_to_THPT_2025.tex"]

    target_line = next(
        i for i, ln in enumerate(bundle["De_101.tex"].splitlines(), start=1) if "% LUMI_Q_START:q-p2-1" in ln
    ) + 1
    mapped = parse_tex_log_errors(
        bundle["De_101.tex"],
        f"! Missing $ inserted.\nl.{target_line} x_1\n",
    )
    assert mapped[0]["question_id"] == "q-p2-1"
    assert "Missing $ inserted." in mapped[0]["message"]


def test_export_api_worker_permissions_and_rule_b7(world, tmp_path):
    world.document.library_owner_id = world.primary.id
    world.document.library_grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=uuid4(),
        source_id="lib-secret-source",
        title="Tai lieu mat thu vien GV",
        version_number=1,
        access_scope="TEACHER_LIBRARY",
    )
    settings, questions = _thpt_sample_payload(world, with_teacher_library=True)

    # Draft with unreviewed question blocked (Rule D1)
    created = world.call("POST", world.base + "/assessments", world.primary, expected=201, json={}).json()
    draft_path = f"{world.base}/assessments/{created['assessment_id']}"
    world.call(
        "PUT",
        draft_path + "/draft",
        world.primary,
        json={"expected_revision": 1, "settings": settings, "questions": [questions[0]]},
    )
    world.call(
        "POST",
        f"{world.base}/activities/{created['assessment_id']}/versions/{created['version_id']}/exports",
        world.primary,
        expected=422,
        json={},
    )

    # Lint endpoint detects unsafe LaTeX and returns exact question_id
    lint_resp = world.call(
        "POST",
        f"{world.base}/exam-exports/lint",
        world.primary,
        json={"questions": [{"id": "q-x", "prompt": "Bad $\\write18{id}$"}]},
    ).json()
    assert lint_resp["valid"] is False
    assert lint_resp["errors"][0]["question_id"] == "q-x"

    _pub_path, published = publish_assessment(world, settings=settings, questions=questions)
    ver_id = published["version_id"]
    export_url = f"{world.base}/activities/{published['assessment_id']}/versions/{ver_id}/exports"

    # Student forbidden
    world.call("POST", export_url, world.student, expected=403, json={})

    # Teacher full export keeps TEACHER_LIBRARY source in .tex bundle
    teacher_job = world.call(
        "POST",
        export_url,
        world.primary,
        expected=201,
        json={
            "form_codes": ["101", "102"],
            "seed": 77,
            "audience_mode": "TEACHER_FULL",
            "artifacts": [
                "exam_pdfs",
                "merged_exam_pdf",
                "answer_table_pdf",
                "solutions_pdf",
                "bubble_sheet_pdf",
                "matrix_pdf",
                "tex_source_zip",
            ],
        },
    ).json()

    # Student-safe export strips TEACHER_LIBRARY completely (Rule B7)
    student_safe_job = world.call(
        "POST",
        export_url,
        world.primary,
        expected=201,
        json={
            "form_codes": ["101"],
            "seed": 77,
            "audience_mode": "STUDENT_SAFE",
            "artifacts": ["solutions_pdf", "tex_source_zip"],
        },
    ).json()

    # Run worker over both jobs
    blob_store: LocalFsBlobStore = world.client.app.state.blob_store
    compiler = FakeLatexCompiler()
    assert process_next_export_job(world.database, blob_store, compiler) == UUID(teacher_job["id"])
    assert process_next_export_job(world.database, blob_store, compiler) == UUID(student_safe_job["id"])
    assert process_next_export_job(world.database, blob_store, compiler) is None

    teacher_done = world.call("GET", f"{world.base}/exam-exports/{teacher_job['id']}", world.primary).json()
    assert teacher_done["status"] == "COMPLETED"
    assert len(teacher_done["files"]) == 8  # 2 exam_pdfs + merged + answer + solutions + bubble + matrix + zip
    merged_file = next(f for f in teacher_done["files"] if f["kind"] == "merged_exam_pdf")
    merged_dl = world.call(
        "GET",
        f"{world.base}/exam-exports/{teacher_job['id']}/files/{merged_file['file_id']}",
        world.primary,
    )
    assert merged_dl.headers["x-content-type-options"] == "nosniff"
    assert merged_dl.content.startswith(b"%PDF-")
    assert len(PdfReader(io.BytesIO(merged_dl.content)).pages) == 2

    # Check ZIP contents for TEACHER_FULL vs STUDENT_SAFE (Rule B7)
    t_zip_file = next(f for f in teacher_done["files"] if f["kind"] == "tex_source_zip")
    t_zip_bytes = world.call(
        "GET",
        f"{world.base}/exam-exports/{teacher_job['id']}/files/{t_zip_file['file_id']}",
        world.primary,
    ).content
    with zipfile.ZipFile(io.BytesIO(t_zip_bytes)) as zf:
        t_solutions_tex = zf.read("Loi_giai_chi_tiet.tex").decode("utf-8")
        assert "Tai lieu mat thu vien GV" in t_solutions_tex
        assert "Trich doan bi mat chi GV biet." in t_solutions_tex

    student_done = world.call("GET", f"{world.base}/exam-exports/{student_safe_job['id']}", world.assisting).json()
    s_zip_file = next(f for f in student_done["files"] if f["kind"] == "tex_source_zip")
    s_zip_bytes = world.call(
        "GET",
        f"{world.base}/exam-exports/{student_safe_job['id']}/files/{s_zip_file['file_id']}",
        world.assisting,
    ).content
    with zipfile.ZipFile(io.BytesIO(s_zip_bytes)) as zf:
        s_solutions_tex = zf.read("Loi_giai_chi_tiet.tex").decode("utf-8")
        assert "Tai lieu mat thu vien GV" not in s_solutions_tex
        assert "Trich doan bi mat chi GV biet." not in s_solutions_tex
        assert "SGK Hoa 10" in s_solutions_tex

    # Revoked CLASS_GRANT also masked for subsequent STUDENT_SAFE export (Rule B6)
    world.document.revoked = True
    revoked_job = world.call(
        "POST",
        export_url,
        world.primary,
        expected=201,
        json={"form_codes": ["101"], "seed": 77, "audience_mode": "STUDENT_SAFE", "artifacts": ["tex_source_zip"]},
    ).json()
    process_next_export_job(world.database, blob_store, compiler)
    revoked_done = world.call("GET", f"{world.base}/exam-exports/{revoked_job['id']}", world.primary).json()
    revoked_zip_id = revoked_done["files"][0]["file_id"]
    revoked_zip_bytes = world.call(
        "GET", f"{world.base}/exam-exports/{revoked_job['id']}/files/{revoked_zip_id}", world.primary
    ).content
    with zipfile.ZipFile(io.BytesIO(revoked_zip_bytes)) as zf:
        revoked_tex = zf.read("Loi_giai_chi_tiet.tex").decode("utf-8")
        assert "SGK Hoa 10" not in revoked_tex
        assert "Phan tu nuoc gom 2 nguyen tu H" not in revoked_tex

    # Archived class blocks new export creation (409) while existing exports stay downloadable (F5/H5)
    world.core.archived.add(world.core.class_id)
    world.call("POST", export_url, world.primary, expected=409, json={})
    assert world.call("GET", f"{world.base}/exam-exports/{teacher_job['id']}", world.primary).status_code == 200
    assert (
        world.call(
            "GET", f"{world.base}/exam-exports/{teacher_job['id']}/files/{merged_file['file_id']}", world.primary
        ).status_code
        == 200
    )

    # Compile failure records structured error with offending question_id
    world.core.archived.remove(world.core.class_id)
    fail_job = world.call(
        "POST",
        export_url,
        world.primary,
        expected=201,
        json={"form_codes": ["101"], "artifacts": ["exam_pdfs"]},
    ).json()
    failing_compiler = FakeLatexCompiler(fail_filename="De_101.tex")
    process_next_export_job(world.database, blob_store, failing_compiler)
    fail_done = world.call("GET", f"{world.base}/exam-exports/{fail_job['id']}", world.primary).json()
    assert fail_done["status"] == "FAILED"
    assert fail_done["error_code"] == "LATEX_COMPILE_FAILED"
    assert fail_done["compile_errors"][0]["question_id"] != ""

    with world.database.SessionLocal() as session:
        assert session.get(ExamExportJob, UUID(fail_job["id"])).status == "FAILED"
    assert build_tex_source_zip({"a.tex": "hi"}).startswith(b"PK\x03\x04")


def test_internal_bank_coverage_and_exam_paper_import_to_pdf_loop(world):
    world.document.library_owner_id = world.primary.id
    world.document.library_grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=uuid4(),
        source_id="lib-secret-paper-src",
        title="Tai lieu mat cua giao vien",
        version_number=1,
        access_scope="TEACHER_LIBRARY",
    )
    export_key = str(uuid4())
    item_ids = [str(uuid4()) for _ in range(4)]

    import_payload = {
        "class_id": str(world.core.class_id),
        "school_id": str(world.core.school_id),
        "idempotency_key": export_key,
        "approved_by": str(world.primary.id),
        "target_kind": "ASSESSMENT",
        "title": "Đề THPT 2025 AI Sinh",
        "topic": "Hóa học",
        "code": "AI-THPT-01",
        "exam_format": "THPT_2025",
        "sections": [
            {"key": "PART_1", "title": "PHẦN I. Trắc nghiệm 1 lựa chọn", "item_type": "single_choice"},
            {"key": "PART_2", "title": "PHẦN II. Đúng sai", "item_type": "true_false"},
            {"key": "PART_3", "title": "PHẦN III. Trả lời ngắn", "item_type": "short_answer"},
            {"key": "PART_4", "title": "PHẦN IV. Tự luận", "item_type": "short_essay"},
        ],
        "scoring_rules": {"true_false_mode": "tiered_2025"},
        "duration_minutes": 50,
        "items": [
            {
                "idempotency_key": item_ids[0],
                "generated_by": "AI",
                "level": "biet",
                "edited_after_generation": False,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": item_ids[0]},
                "sources": [
                    {
                        "source_id": world.document.grant.source_id,
                        "quote": "Trích đoạn công khai từ SGK lớp.",
                        "source_spans": [{"start": 0, "end": 10, "page": 8}],
                    }
                ],
                "section_key": "PART_1",
                "cognitive_level": "biet",
                "topic": "Chương 1",
                "points": 0.25,
                "item": {
                    "type": "single_choice",
                    "stem": "Chất nào là axit mạnh?",
                    "correct_answer": "$\\ce{HCl}$",
                    "distractors": [
                        {"text": "$\\ce{CH3COOH}$", "misconception": "axit yếu"},
                        {"text": "$\\ce{H2O}$", "misconception": "trung tính"},
                        {"text": "$\\ce{NaCl}$", "misconception": "muối"},
                    ],
                    "explanation": "$\\ce{HCl}$ là axit mạnh.",
                },
            },
            {
                "idempotency_key": item_ids[1],
                "generated_by": "AI",
                "level": "hieu",
                "edited_after_generation": False,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": item_ids[1]},
                "sources": [
                    {
                        "source_id": world.document.library_grant.source_id,
                        "quote": "Trích đoạn bí mật chỉ GV biết.",
                        "source_spans": [{"start": 0, "end": 10, "page": 33}],
                        "statement_label": "a",
                    }
                ],
                "section_key": "PART_2",
                "cognitive_level": "hieu",
                "topic": "Chương 1",
                "points": 1.0,
                "item": {
                    "type": "true_false_4",
                    "context": "Xét dung dịch $\\ce{H2SO4}$ loãng.",
                    "statements": [
                        {"text": "Làm quỳ tím hóa đỏ.", "truth": True},
                        {"text": "Tác dụng với $\\ce{Zn}$.", "truth": True},
                        {"text": "Là axit yếu.", "truth": False},
                        {"text": "Không dẫn điện.", "truth": False},
                    ],
                    "explanation": "Axit sunfuric loãng là axit mạnh.",
                },
            },
            {
                "idempotency_key": item_ids[2],
                "generated_by": "AI",
                "level": "van_dung",
                "edited_after_generation": False,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": item_ids[2]},
                "sources": [],
                "section_key": "PART_3",
                "cognitive_level": "van_dung",
                "topic": "Chương 2",
                "points": 0.25,
                "answer_format": "thpt_4char_numeric",
                "item": {
                    "type": "short_answer",
                    "stem": "Biết $\\Delta H = -1,5$ kJ. Ghi giá trị này:",
                    "answer": {"kind": "number", "value": "-1,5", "accepted": [], "tolerance": 0.01},
                    "explanation": "Đáp án $-1,5$.",
                },
            },
            {
                "idempotency_key": item_ids[3],
                "generated_by": "AI",
                "level": "van_dung",
                "edited_after_generation": False,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": item_ids[3]},
                "sources": [],
                "section_key": "PART_4",
                "cognitive_level": "van_dung",
                "topic": "Chương 2",
                "points": 1.5,
                "item": {
                    "type": "short_essay",
                    "stem": "Trình bày bản chất phản ứng oxi hóa khử.",
                    "rubric": "Nêu sự cho và nhận electron.",
                },
            },
        ],
    }

    headers = {**INTERNAL, "Idempotency-Key": export_key}
    receipt = world.call(
        "POST",
        "/internal/v1/exam-papers/import",
        expected=201,
        headers=headers,
        json=import_payload,
    ).json()
    assert receipt["question_count"] == 4
    assert len(receipt["learning_item_ids"]) == 4

    replay = world.call(
        "POST",
        "/internal/v1/exam-papers/import",
        expected=200,
        headers=headers,
        json=import_payload,
    ).json()
    assert replay == receipt

    world.call(
        "POST",
        "/internal/v1/exam-papers/import",
        expected=409,
        headers=headers,
        json={**import_payload, "title": "Changed title"},
    )

    cov = world.call(
        "POST",
        "/internal/v1/bank/coverage",
        expected=200,
        headers=INTERNAL,
        json={"school_id": str(world.core.school_id), "class_id": str(world.core.class_id)},
    ).json()
    assert cov["total_items"] == 4
    assert cov["by_type"]["short_essay"] == 1
    assert len(cov["recent_texts"]) == 4

    # Export imported paper to STUDENT_SAFE PDF + .tex zip via Đợt 1 pipeline
    export_res = world.call(
        "POST",
        f"{world.base}/activities/{receipt['activity_id']}/versions/{receipt['version_id']}/exports",
        world.primary,
        expected=201,
        json={
            "form_codes": ["101"],
            "seed": 2025,
            "audience_mode": "STUDENT_SAFE",
            "artifacts": ["exam_pdfs", "solutions_pdf", "tex_source_zip"],
        },
    ).json()
    blob_store: LocalFsBlobStore = world.client.app.state.blob_store
    compiler = FakeLatexCompiler()
    assert process_next_export_job(world.database, blob_store, compiler) == UUID(export_res["id"])
    done = world.call("GET", f"{world.base}/exam-exports/{export_res['id']}", world.primary).json()
    assert done["status"] == "COMPLETED"
    zip_file = next(f for f in done["files"] if f["kind"] == "tex_source_zip")
    zip_bytes = world.call(
        "GET", f"{world.base}/exam-exports/{export_res['id']}/files/{zip_file['file_id']}", world.primary
    ).content
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        sol_tex = zf.read("Loi_giai_chi_tiet.tex").decode("utf-8")
        assert "Shared material" in sol_tex
        assert "Trích đoạn công khai từ SGK lớp." in sol_tex
        assert "Tai lieu mat cua giao vien" not in sol_tex
        assert "Trích đoạn bí mật chỉ GV biết." not in sol_tex
