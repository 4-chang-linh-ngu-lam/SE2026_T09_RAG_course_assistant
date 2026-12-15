"""P1 RAG unit tests: Schema A' (connector + verified check_question), natural prompts, and step grade sync."""
from __future__ import annotations

from types import SimpleNamespace

from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.quick import (
    CHECK_QUESTION_CHARS,
    CONNECTORS,
    GENERAL_CONNECTORS,
    QUICK_V2,
    build_messages_v2,
    build_schema_v2,
    check_question_verifier,
    validate_v2,
)
from rag.generation.tasks.qa.render import (
    CHECK_QUESTION_LABEL,
    STATUS_NOTICE,
    mask_revoked,
    render_answer,
)
from rag.generation.tasks.qa.step import _check_messages, _turn_messages


def _sample_evidence():
    text = (
        "Định luật Newton về sự làm lạnh nêu rằng tốc độ thay đổi nhiệt độ của vật "
        "tỉ lệ thuận với hiệu số giữa nhiệt độ vật T và nhiệt độ môi trường T_{const}."
    )
    return [
        {
            "id": "S1",
            "title": "Phương trình vi phân",
            "text": text,
            "record": {
                "source_id": "doc1",
                "text": text,
                "source_spans": [
                    {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": 9}
                ],
            },
        }
    ]


def test_schema_a_prime_connectors_and_check_question_validation():
    ev = _sample_evidence()
    cfg_general = TutorConfig(allow_general_knowledge=True).to_dict()
    schema = build_schema_v2({"question": "Giải thích làm nguội?", "config": cfg_general}, ev)
    branches = {b["properties"]["status"]["const"]: b for b in schema["oneOf"]}
    assert "check_question" in branches["answered"]["properties"]
    assert "check_question" in branches["partially_answered"]["properties"]
    assert "check_question" not in branches["insufficient_evidence"]["properties"]
    claim_options = branches["answered"]["properties"]["claims"]["items"]["oneOf"]
    assert claim_options[0]["properties"]["connector"]["enum"] == list(CONNECTORS)
    assert claim_options[1]["properties"]["connector"]["enum"] == list(GENERAL_CONNECTORS)
    assert "Ví dụ trong sách" not in GENERAL_CONNECTORS

    validated = validate_v2(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Tốc độ thay đổi nhiệt độ tỉ lệ thuận với hiệu nhiệt độ vật và môi trường.",
                    "basis": "source",
                    "cite": ["S1.1"],
                    "connector": "Trước hết",
                },
                {
                    "text": "Đây là mô hình cơ bản trong truyền nhiệt.",
                    "basis": "general",
                    "connector": "Ví dụ trong sách",
                },
            ],
            "missing_parts": [],
            "check_question": "Hiệu số nhiệt độ trong định luật Newton gồm hai đại lượng nào?",
        },
        {"question": "Giải thích định luật Newton", "config": cfg_general},
        ev,
    )
    assert validated["claims"][0]["connector"] == "Trước hết"
    assert "connector" not in validated["claims"][1]
    assert len(validated["check_question"]) <= CHECK_QUESTION_CHARS
    assert validated["check_question"].endswith("?")


def test_check_question_verifier_drops_ungrounded_and_guidance_leaks():
    base_claims = [
        {
            "text": "Phương trình làm lạnh Newton có dạng T' = k(T - T_{const}).",
            "basis": "source",
            "evidence": [],
        }
    ]
    ctx_normal = SimpleNamespace(task_input={"question": "Quá trình làm nguội là gì?"})
    ok = check_question_verifier(
        {
            "status": "answered",
            "claims": base_claims,
            "check_question": "Trong phương trình trên, đại lượng T_{const} biểu thị gì?",
        },
        ctx_normal,
    )
    assert ok.flags == []
    assert "check_question" in ok.value

    bad_number = check_question_verifier(
        {
            "status": "answered",
            "claims": base_claims,
            "check_question": "Nếu nhiệt độ môi trường là 5730 độ thì sau 99 giây ra sao?",
        },
        ctx_normal,
    )
    assert "check_question" not in bad_number.value
    assert "check_question_dropped_ungrounded" in bad_number.flags

    ctx_guide = SimpleNamespace(
        task_input={"question": "Giải phương trình y'' - 5y' + 6y = 0", "guidance_only": True}
    )
    leaked = check_question_verifier(
        {
            "status": "answered",
            "claims": [{"text": "Lập phương trình đặc trưng.", "basis": "source", "evidence": []}],
            "check_question": "Vì sao nghiệm là x = 2?",
        },
        ctx_guide,
    )
    assert "check_question" not in leaked.value
    assert "check_question_dropped_guidance_leak" in leaked.flags
    assert check_question_verifier in QUICK_V2.verifiers


def test_render_connectors_check_question_and_b6_revocation():
    rendered = render_answer(
        {
            "status": "partially_answered",
            "claims": [
                {
                    "text": "Tốc độ thay đổi nhiệt độ tỉ lệ với T - T_{const}.",
                    "basis": "source",
                    "connector": "Trước hết",
                    "evidence": [{"source_id": "doc1", "quote": "q1", "source_spans": []}],
                },
                {
                    "text": "PTVP này có thể giải bằng phương pháp tách biến.",
                    "basis": "source",
                    "connector": "Cụ thể",
                    "evidence": [{"source_id": "doc1", "quote": "q2", "source_spans": []}],
                },
            ],
            "missing_parts": ["ví dụ minh họa"],
            "check_question": "Ta cần tìm $ T_{const} $ trước hay biến số nào?",
        },
        lambda *_a: {"document": "PTVP", "page": 9},
    )
    assert "những phần chưa có trong tài liệu được ghi rõ bên dưới" in STATUS_NOTICE["partially_answered"]
    assert rendered["claims"][0]["text"].startswith("Trước hết, tốc độ")
    assert rendered["claims"][1]["text"].startswith("Cụ thể, PTVP")
    assert rendered["check_question"] == "Ta cần tìm $T_{const}$ trước hay biến số nào?"
    assert rendered["claims"][-1]["label"] == CHECK_QUESTION_LABEL
    assert rendered["claims"][-1]["basis"] == "general"

    revoked = mask_revoked(rendered, allowed_source_ids=())
    assert "check_question" not in revoked
    assert all(c.get("label") != CHECK_QUESTION_LABEL for c in revoked["claims"])


def test_prompts_sync_grade_pronouns_and_avoid_robotic_labels():
    ev = _sample_evidence()
    sys_quick = build_messages_v2(
        {"question": "Quá trình làm nguội là gì?", "grade": 8, "config": TutorConfig().to_dict()},
        ev,
    )[0]["content"]
    assert "Lumi – em" in sys_quick
    assert "Định nghĩa:, Hiện tượng:" in sys_quick
    assert "{" not in sys_quick and "}" not in sys_quick

    turn_8 = _turn_messages(
        {
            "op": "hint",
            "problem": "Giải phương trình",
            "step_number": 1,
            "total_steps": 2,
            "goal": "Lập PTĐT",
            "expected": "r^2 = 1",
            "hint_level": 1,
            "guidance_level": "balanced",
            "grade": 8,
        },
        [],
    )[0]["content"]
    assert "Lumi – em" in turn_8
    assert "{" not in turn_8 and "}" not in turn_8

    check_11 = _check_messages(
        {
            "problem": "Giải phương trình",
            "goal": "Lập PTĐT",
            "expected": "r^2 = 1",
            "student_answer": "r = 1",
            "grade": 11,
        },
        [],
    )[0]["content"]
    assert "mình – bạn" in check_11
    assert "{" not in check_11 and "}" not in check_11
