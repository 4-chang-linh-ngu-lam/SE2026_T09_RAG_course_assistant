import pytest

from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.tasks.quiz.blueprint import fill_blueprint, parse_quiz_spec
from rag.generation.tasks.quiz.checks import (
    deterministic_flags,
    find_latex_syntax_issues,
    is_valid_thpt_4char_numeric,
    text_external_reference_issue,
)
from rag.generation.tasks.quiz.exam_critic import evaluate_exam
from rag.generation.tasks.quiz.facts import cache_key
from rag.generation.tasks.quiz.job import run_job
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units
from rag.generation.tasks.quiz.preflight import analyze_coverage
from rag.generation.tasks.quiz.presets import build_matrix_from_preset, list_presets
from rag.generation.tasks.quiz.verify import ITEM_SPECS


def _tokens(text: str) -> int:
    return len(text) // 4 + 1


@pytest.mark.unit
def test_thpt_presets_and_matrix_builder():
    presets = {p["id"]: p for p in list_presets()}
    assert {"thpt_2025_toan", "thpt_2025_khtn", "thpt_2025_khxh", "hybrid_70_30"} <= set(presets)
    for pid, preset in presets.items():
        assert preset["total_points"] == 10.0, pid

    rows = build_matrix_from_preset("thpt_2025_khtn", ["Chương 1", "Chương 2"])
    assert sum(r["count"] for r in rows) == 28
    assert sum(r["count"] * r["points"] for r in rows) == 10.0
    assert {r["section_key"] for r in rows} == {"PART_1", "PART_2", "PART_3"}


def _level_counts(rows, **match):
    out = {}
    for row in rows:
        if all(row[k] == v for k, v in match.items()):
            key = (row["level"], row["source"])
            out[key] = out.get(key, 0) + row["count"]
    return out


@pytest.mark.unit
def test_preset_matrix_mixes_levels_inside_every_part():
    rows = build_matrix_from_preset("thpt_2025_toan", ["Chương 1"])
    # One section used to put all of Part I on Biết and all of Part III on Vận dụng.
    assert _level_counts(rows, section_key="PART_1") == {
        ("biet", "theory"): 4, ("hieu", "theory"): 4, ("van_dung", "theory"): 4}
    assert _level_counts(rows, section_key="PART_3") == {
        ("biet", "theory"): 2, ("hieu", "theory"): 2, ("van_dung", "theory"): 2}
    assert sum(r["count"] * r["points"] for r in rows) == 10.0

    many = build_matrix_from_preset("thpt_2025_khtn", ["C1", "C2", "C3", "C4", "C5"])
    assert sum(r["count"] for r in many) == 28
    per_section = {}
    for row in many:
        per_section[row["section"]] = per_section.get(row["section"], 0) + row["count"]
    # Remainders rotate across sections instead of always landing on the first ones.
    assert max(per_section.values()) - min(per_section.values()) <= 1


@pytest.mark.unit
def test_preset_matrix_takes_exercises_only_for_application_levels():
    mixed = build_matrix_from_preset("hybrid_70_30", ["Bài 1"], source="mixed")
    assert _level_counts(mixed, section_key="PART_1") == {
        ("biet", "theory"): 6, ("hieu", "theory"): 5, ("van_dung", "exercise"): 5}
    # True/false never comes from exercises.
    assert all(r["source"] == "theory" for r in mixed if r["section_key"] == "PART_2")

    exercise = build_matrix_from_preset("hybrid_70_30", ["Bài 1"], source="exercise")
    assert _level_counts(exercise, section_key="PART_1") == {
        ("biet", "theory"): 6, ("van_dung", "exercise"): 10}

    # Sections without exercises keep those items on theory.
    gated = build_matrix_from_preset("hybrid_70_30", ["Bài 1", "Bài 2"], source="exercise",
                                     exercise_sections={1})
    assert all(r["source"] == "theory" for r in gated if r["section"] == "Bài 1")
    assert any(r["source"] == "exercise" for r in gated if r["section"] == "Bài 2")
    for rows in (mixed, exercise, gated):
        assert sum(r["count"] for r in rows) == 24
        assert sum(r["count"] * r["points"] for r in rows) == 10.0
        spec = parse_quiz_spec({
            "class_id": "c", "purpose": "ASSESSMENT_DRAFT", "grade": 10,
            "scope": [{"document_version_id": "doc-v1"}], "matrix": rows, "content": "mixed"})
        assert all(row.level == "van_dung" for row in spec.matrix if row.source == "exercise")
    with pytest.raises(ValueError, match="invalid_source"):
        build_matrix_from_preset("hybrid_70_30", ["Bài 1"], source="bai_tap")


@pytest.mark.unit
def test_external_reference_check_spares_shape_counts_and_catches_book_pages():
    for ok in ("Trong hình 4 cạnh đều nhau, tổng các góc trong là bao nhiêu?",
               "Một tam giác có trong hình 3 đỉnh A, B, C.",
               "Ở hình 6 lần gấp, diện tích giảm bao nhiêu?"):
        assert text_external_reference_issue(ok) is None, ok
    for bad, code in (("Cho hình 3.2, tính diện tích.", "missing_visual_reference"),
                      ("Quan sát hình 5, cho biết vật nào nặng hơn?", "missing_visual_reference"),
                      ("Trong hình 4. Tính chu vi.", "missing_visual_reference"),
                      ("Giải bài 5 trang 42 với số mới.", "missing_document_context"),
                      ("Theo SGK trang 12, định nghĩa nào đúng?", "missing_document_context"),
                      ("Ví dụ 2 (tr. 30) cho biết gì?", "missing_document_context")):
        assert text_external_reference_issue(bad) == code, bad


@pytest.mark.unit
def test_exercise_variant_rejection_gets_retry_feedback():
    spec = ITEM_SPECS["short_answer"]
    hint = spec.retry_hint("exercise_variant_unverified")
    assert hint and "computation" in hint


@pytest.mark.unit
def test_blueprint_ku_diversity_and_metadata_propagation(record):
    u1_txt = " ".join(f"Chuong 1 kien thuc so {i}." for i in range(12))
    u2_txt = " ".join(f"Chuong 1 phan hai kien thuc so {i}." for i in range(12))
    kus = build_knowledge_units(
        [
            record(u1_txt, section_path=("Chương 1", "Bài 1"), record_id="u1"),
            record(u2_txt, section_path=("Chương 1", "Bài 2"), record_id="u2", offset=500),
        ],
        count_tokens=_tokens,
        max_tokens=400,
    )
    facts_by_ku = {
        u.id: [
            {"id": f"{u.id}-f{idx}", "statement": f"Fact {idx} of {u.id}", "kind": "property", "level_hint": "biet"}
            for idx in range(4)
        ]
        for u in kus
    }
    spec = parse_quiz_spec(
        {
            "class_id": "class-1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [
                {
                    "section": ["Chương 1"],
                    "section_key": "PART_3",
                    "type": "short_answer",
                    "level": "biet",
                    "count": 4,
                    "points": 0.25,
                    "answer_format": "thpt_4char_numeric",
                }
            ],
        }
    )
    plan = fill_blueprint(spec, kus, facts_by_ku, seed=7)
    assert len(plan["slots"]) == 4
    assert {s["ku_id"] for s in plan["slots"]} == {kus[0].id, kus[1].id}
    assert all(s["section_key"] == "PART_3" and s["points"] == 0.25 for s in plan["slots"])
    assert all(s["answer_format"] == "thpt_4char_numeric" for s in plan["slots"])


@pytest.mark.unit
def test_checks_thpt_4char_numeric_and_latex_validation():
    assert is_valid_thpt_4char_numeric("-1,5") is True
    assert is_valid_thpt_4char_numeric("24.8") is True
    assert is_valid_thpt_4char_numeric("1205") is True
    for bad in ("12345", "abc", "1,,2", "-,5", ",5", "1,"):
        assert is_valid_thpt_4char_numeric(bad) is False

    assert find_latex_syntax_issues(["Cho $\\frac{1}{2}$ và $\\ce{H2SO4}$."]) == []
    assert find_latex_syntax_issues(["Thiếu đóng $x + 1"])
    assert find_latex_syntax_issues(["Injection $\\write18{id}$"])
    assert find_latex_syntax_issues(["$\\input{/etc/passwd}$"])

    sa_bad = {
        "type": "short_answer",
        "stem": "Tính x (thiếu đóng $x+1).",
        "answer": {"kind": "number", "value": "12345", "unit": "", "tolerance": 0, "computation_verified": True},
        "explanation": "Đáp án 12345.",
    }
    flags = deterministic_flags(sa_bad, "Đáp án 12345.", answer_format="thpt_4char_numeric")
    assert "thpt_4char_numeric_invalid" in flags
    assert "latex_math_syntax_issue" in flags


@pytest.mark.unit
def test_preflight_coverage_statuses(record):
    long_text = " ".join("Phản ứng oxi hóa khử luôn có sự thay đổi số oxi hóa của nguyên tố." for _ in range(5))
    kus = build_knowledge_units(
        [
            record(long_text, section_path=("Chương 1", "Bài 1"), record_id="a"),
            record(long_text + " Mở rộng.", section_path=("Chương 1", "Bài 2"), record_id="b", offset=400),
        ],
        count_tokens=_tokens,
        max_tokens=400,
    )
    cached = {
        cache_key(kus[0], use_sentence_ids=False): [
            {"id": "f1", "statement": "S1", "kind": "property", "level_hint": "biet"},
            {"id": "f2", "statement": "S2", "kind": "property", "level_hint": "biet"},
        ]
    }
    spec = parse_quiz_spec(
        {
            "class_id": "class-1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 10,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [
                {"section": "Bài 1", "section_key": "PART_1", "type": "single_choice", "level": "biet", "count": 2, "points": 0.25},
                {"section": "Bài 1", "section_key": "PART_2", "type": "true_false_4", "level": "van_dung", "count": 2, "points": 1.0},
                {"section": "Bài 2", "section_key": "PART_3", "type": "short_answer", "level": "hieu", "count": 2, "points": 0.25},
                {"section": "Bài 99", "section_key": "PART_4", "type": "short_essay", "level": "van_dung", "count": 1, "points": 1.5},
            ],
        }
    )
    report = analyze_coverage(
        spec,
        kus,
        cached,
        bank_summary={"total_items": 12, "by_topic_type": [
            {"topic": "Bài 1", "type": "single_choice", "count": 3},
            # Untagged bank items cannot be attributed to any row.
            {"topic": "", "type": "single_choice", "count": 7},
        ]},
    )
    by_sec = {r["section_key"]: r for r in report["rows"]}
    assert by_sec["PART_1"]["status"] == "ok"
    assert by_sec["PART_1"]["bank_candidates"] == 3
    assert by_sec["PART_2"]["status"] == "tight"
    assert by_sec["PART_3"]["status"] == "uncached"
    assert by_sec["PART_4"]["status"] == "shortage"
    assert report["summary"]["has_hard_shortage"] is True
    assert report["summary"]["total_points"] == 4.5


@pytest.mark.unit
def test_exam_critic_cross_part_leakage_and_run_job_escalation(fake_generator, record):
    txt = (
        "Este etyl axetat có công thức cấu tạo thu gọn là CH3COOC2H5 và có mùi thơm hoa quả. "
        "Phản ứng thủy phân este trong môi trường kiềm gọi là phản ứng xà phòng hóa. "
        "Khi đun nóng axit axetic với etanol có xúc tác H2SO4 đặc thu được etyl axetat."
    )
    kus = build_knowledge_units(
        [record(txt, section_path=("Chương 1", "Este"), record_id="este")],
        count_tokens=_tokens,
        max_tokens=400,
    )

    def responder(task, payload, schema, call):
        def _quote(frag):
            for node in str(schema).splitlines():
                _ = node
            enums = []
            def walk(obj):
                if isinstance(obj, dict):
                    if "enum" in obj and obj.get("maxLength") == 160:
                        enums.extend(obj["enum"])
                    for v in obj.values():
                        walk(v)
                elif isinstance(obj, list):
                    for v in obj:
                        walk(v)
            walk(schema)
            return next(e for e in enums if frag in e)

        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Este etyl axetat có công thức cấu tạo là CH3COOC2H5 và có mùi thơm.",
                        "kind": "property",
                        "level_hint": "biet",
                        "quotes": [{"id": "S1", "quote": _quote("CH3COOC2H5")}],
                    },
                    {
                        "statement": "Thủy phân este trong kiềm là phản ứng xà phòng hóa.",
                        "kind": "definition",
                        "level_hint": "biet",
                        "quotes": [{"id": "S1", "quote": _quote("xà phòng hóa")}],
                    },
                ]
            }
        if task == "quiz.visual_plan":
            return {"use_visual": False, "placement": "stem", "pedagogy_focus": "", "visual": None}
        if task == "quiz.item.single_choice":
            return {
                "stem": "Công thức hóa học của etyl axetat là gì?",
                "correct_answer": "Este etyl axetat có công thức là CH3COOC2H5",
                "distractors": [
                    {"text": "HCOOCH3", "misconception": "metyl fomat"},
                    {"text": "CH3COOH", "misconception": "axit axetic"},
                    {"text": "C2H5OH", "misconception": "etanol"},
                ],
                "explanation": "CH3COOC2H5 là etyl axetat.",
                "evidence": [{"id": "S1", "quote": _quote("CH3COOC2H5")}],
            }
        if task == "quiz.item.short_answer":
            return {
                "stem": "Biết este etyl axetat có công thức là CH3COOC2H5 và mùi thơm hoa quả. Phản ứng thủy phân trong kiềm gọi là gì?",
                "answer": {"kind": "text", "value": "xà phòng hóa", "accepted": []},
                "explanation": "Thủy phân trong kiềm là xà phòng hóa.",
                "evidence": [{"id": "S1", "quote": _quote("xà phòng hóa")}],
            }
        raise AssertionError(task)

    spec = parse_quiz_spec(
        {
            "class_id": "class-1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [
                {"section": "Este", "section_key": "PART_1", "type": "single_choice", "level": "biet", "count": 1, "points": 0.25},
                {"section": "Este", "section_key": "PART_3", "type": "short_answer", "level": "biet", "count": 1, "points": 0.25},
            ],
        }
    )
    job = run_job(GroundedTaskPipeline(fake_generator(responder)), spec, kus, job_id="critic-1", verify="basic")
    assert "exam_critic" in job
    assert "possible_answer_leakage" in job["exam_critic"]["warnings"]
    leaked_slot = next(d for d in job["drafts"] if "possible_answer_leakage" in d["flags"])
    assert leaked_slot["status"] == "FLAGGED"

    # Direct evaluate_exam also checks cross_part_fact_overlap, embedding leakage, and key skew
    skewed_layouts = [{"slot_id": f"r0-{i}", "type": "single_choice", "key": ["A"]} for i in range(8)]
    skewed_drafts = [
        {
            "slot_id": f"r0-{i}",
            "section_key": "PART_1" if i < 7 else "PART_2",
            "type": "single_choice",
            "level": "biet",
            "points": 0.25,
            "fact_ids": ["shared-f1"] if i in (0, 7) else [f"f-{i}"],
            "status": "PASSED",
            "flags": [],
            "item": {
                "type": "single_choice",
                "stem": f"Câu hỏi khác biệt {i}",
                "correct_answer": "AlphaBetaGamma",
                "distractors": [{"text": "B"}, {"text": "C"}, {"text": "D"}],
            },
        }
        for i in range(8)
    ]
    def fake_embed(texts):
        return [[1.0, 0.0] if "AlphaBetaGamma" in t or "Câu hỏi khác biệt 7" in t else [0.0, 1.0] for t in texts]

    critic = evaluate_exam(skewed_drafts, spec, skewed_layouts, embed=fake_embed)
    assert critic["key_distribution_skewed"] is True
    assert "cross_part_fact_overlap" in critic["warnings"]
    assert "possible_answer_leakage" in critic["warnings"]
