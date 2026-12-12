from datetime import timedelta
from uuid import uuid4

import pytest
from conftest import (
    assessment_settings,
    publish_assignment,
    standard_question,
    start_attempt,
    submit_assignment,
    submit_attempt,
    upload_pdf,
)
from sqlalchemy import func, select

from app.common.audit import AuditEvent
from app.common.db import utcnow
from app.common.errors import AppError
from app.common.outbox import OutboxEvent
from app.integrations.document_client import ActiveGrant
from app.modules.bank.grading_engine import normalize_ai_item_to_bank


def test_teacher_library_visibility_and_student_isolation(world):
    private_doc_id = uuid4()
    private_ver_id = uuid4()
    world.document.library_owner_id = world.primary.id
    world.document.library_grant = ActiveGrant(
        document_id=private_doc_id,
        document_version_id=private_ver_id,
        source_id=str(private_ver_id),
        title="Đề thi mật của thầy",
        version_number=1,
        access_scope="TEACHER_LIBRARY",
    )

    # Practice editor: owner sees TEACHER_LIBRARY; assisting teacher sees only CLASS_GRANT
    created = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "Luyện tập bảo mật", "topic": "Hình học"},
    ).json()
    practice_path = f"{world.base}/practices/{created['practice_id']}"
    primary_editor = world.call("GET", practice_path + "/editor", world.primary).json()
    assisting_editor = world.call("GET", practice_path + "/editor", world.assisting).json()
    assert {s["accessScope"] for s in primary_editor["editor"]["availableClassSources"]} == {
        "CLASS_GRANT",
        "TEACHER_LIBRARY",
    }
    assert [s["accessScope"] for s in assisting_editor["editor"]["availableClassSources"]] == [
        "CLASS_GRANT"
    ]

    priv_q = {
        "id": "q-priv",
        "type": "single_choice",
        "prompt": "Câu hỏi trích từ kho riêng",
        "points": 1,
        "options": [{"id": "o1", "text": "Đúng"}, {"id": "o2", "text": "Sai"}],
        "correctOptionId": "o1",
        "explanation": "Giải thích chi tiết",
        "sourceReference": "Đề thi mật của thầy · Trang 2",
        "sourceRef": {
            "documentId": str(private_doc_id),
            "documentTitle": "Đề thi mật của thầy",
            "versionNumber": 1,
            "locator": "Trang 2",
            "displayText": "Đề thi mật của thầy",
            "source_id": str(private_ver_id),
            "accessScope": "TEACHER_LIBRARY",
            "isAccessible": True,
        },
    }
    saved = world.call(
        "PUT",
        practice_path + "/draft",
        world.primary,
        json={"expected_revision": 1, "questions": [priv_q]},
    ).json()
    reviewed = world.call(
        "POST",
        practice_path + "/questions/q-priv/review",
        world.primary,
        json={"expected_revision": int(saved["revision"]), "approved": True},
    ).json()
    world.call(
        "POST",
        practice_path + "/publish",
        world.primary,
        json={"expected_revision": int(reviewed["revision"])},
    )

    attempt = world.call(
        "POST", practice_path + "/attempts", world.student, expected=201, json={"intent": "start"}
    ).json()
    att_path = f"{practice_path}/attempts/{attempt['attempt_id']}"
    att_body = world.call("GET", att_path, world.student).json()
    assert att_body["questions"][0].get("sourceRef") is None
    assert "sourceReference" not in att_body["questions"][0]
    assert "Đề thi mật" not in world.call("GET", att_path, world.student).text

    checked = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": "q-priv", "answer": {"singleChoiceValue": "o1"}},
    ).json()
    assert checked["sourceRef"] is None and checked["sourceReference"] is None
    world.call("POST", att_path + "/finish", world.student, json={})
    result = world.call("GET", att_path + "/result", world.student).json()
    assert result["questions"][0]["sourceRef"] is None
    assert result["questions"][0]["sourceReference"] is None

    # Assessment editor: owner sees TEACHER_LIBRARY; student attempt hides private source
    as_created = world.call(
        "POST", world.base + "/assessments", world.primary, expected=201, json={}
    ).json()
    as_path = f"{world.base}/assessments/{as_created['assessment_id']}"
    as_draft = world.call("GET", as_path + "/draft", world.primary).json()
    assert {s["access_scope"] for s in as_draft["available_sources"]} == {
        "CLASS_GRANT",
        "TEACHER_LIBRARY",
    }
    as_assisting = world.call("GET", as_path + "/draft", world.assisting).json()
    assert [s["access_scope"] for s in as_assisting["available_sources"]] == ["CLASS_GRANT"]

    # Assignment teacher detail: strictly CLASS_GRANT only (never TEACHER_LIBRARY)
    assign_path, _ = publish_assignment(world)
    assign_teacher = world.call("GET", assign_path, world.primary).json()
    assert [s["document_id"] for s in assign_teacher["available_sources"]] == [
        str(world.document.grant.document_id)
    ]


def test_v2_document_version_mismatch_masks_stale_v1_citation_while_keeping_private_hidden(world):
    doc_id = world.document.grant.document_id
    created = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "Version Citation", "topic": "Đại số"},
    ).json()
    path = f"{world.base}/practices/{created['practice_id']}"
    q = {
        "id": "q-b4",
        "type": "single_choice",
        "prompt": "Hằng đẳng thức?",
        "points": 1,
        "options": [{"id": "a", "text": "A"}, {"id": "b", "text": "B"}],
        "correctOptionId": "a",
        "sourceRef": {
            "documentId": str(doc_id),
            "documentTitle": "Shared material",
            "versionNumber": 1,
            "locator": "Trang 1",
            "displayText": "Shared material",
            "source_id": world.document.grant.source_id,
            "accessScope": "CLASS_GRANT",
        },
    }
    draft = world.call(
        "PUT", path + "/draft", world.primary, json={"expected_revision": 1, "questions": [q]}
    ).json()
    rev = world.call(
        "POST",
        path + "/questions/q-b4/review",
        world.primary,
        json={"expected_revision": int(draft["revision"]), "approved": True},
    ).json()
    world.call("POST", path + "/publish", world.primary, json={"expected_revision": int(rev["revision"])})

    # Advance class grant to v2 -> stale v1 citation is safely masked as inaccessible (D4/B4)
    v2_ver_id = uuid4()
    world.document.grant = ActiveGrant(
        document_id=doc_id,
        document_version_id=v2_ver_id,
        source_id=str(v2_ver_id),
        title="Shared material v2",
        version_number=2,
        access_scope="CLASS_GRANT",
    )
    att = world.call(
        "POST", path + "/attempts", world.student, expected=201, json={"intent": "start"}
    ).json()
    detail = world.call("GET", f"{path}/attempts/{att['attempt_id']}", world.student).json()
    assert detail["questions"][0]["sourceRef"]["accessible"] is False


def test_practice_validation_v2_isolation_and_deepcopy(world):
    created = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "V1 Title", "topic": "V1 Topic"},
    ).json()
    path = f"{world.base}/practices/{created['practice_id']}"

    # Invalid points <= 0 rejected with 422 + Vietnamese message
    bad_pts = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        expected=422,
        json={
            "expected_revision": 1,
            "questions": [
                {
                    "id": "q1",
                    "type": "single_choice",
                    "prompt": "Prompt",
                    "points": 0,
                    "options": [{"id": "a", "text": "1"}, {"id": "b", "text": "2"}],
                    "correctOptionId": "a",
                }
            ],
        },
    ).json()
    assert "Điểm" in bad_pts["error"]["message"]

    # Missing key rejected when approving question
    saved = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        json={
            "expected_revision": 1,
            "questions": [
                {
                    "id": "q1",
                    "type": "single_choice",
                    "prompt": "Chọn đáp án?",
                    "points": 1,
                    "options": [{"id": "a", "text": "Một"}, {"id": "b", "text": "Hai"}],
                }
            ],
        },
    ).json()
    world.call(
        "POST",
        path + "/questions/q1/review",
        world.primary,
        expected=422,
        json={"expected_revision": int(saved["revision"]), "approved": True},
    )

    # Fix key, review, publish v1
    fixed = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        json={
            "expected_revision": int(saved["revision"]),
            "questions": [
                {
                    "id": "q1",
                    "type": "single_choice",
                    "prompt": "Chọn đáp án?",
                    "points": 1,
                    "options": [{"id": "a", "text": "Một"}, {"id": "b", "text": "Hai"}],
                    "correctOptionId": "a",
                }
            ],
        },
    ).json()
    reviewed = world.call(
        "POST",
        path + "/questions/q1/review",
        world.primary,
        json={"expected_revision": int(fixed["revision"]), "approved": True},
    ).json()
    world.call(
        "POST", path + "/publish", world.primary, json={"expected_revision": int(reviewed["revision"])}
    )

    # Create v2 draft and edit title/topic -> live student v1 remains unchanged
    v2 = world.call("POST", path + "/versions", world.primary, expected=201, json={}).json()
    assert v2["version_number"] == 2
    v2_editor = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        json={
            "expected_revision": v2["revision"],
            "title": "V2 Draft Title",
            "topic": "V2 Topic",
            "questions": [
                {
                    "id": "q1",
                    "type": "single_choice",
                    "prompt": "Sửa câu hỏi v2?",
                    "points": 2,
                    "options": [{"id": "a", "text": "Một"}, {"id": "b", "text": "Hai"}],
                    "correctOptionId": "a",
                }
            ],
        },
    ).json()
    assert v2_editor["editor"]["title"] == "V2 Draft Title"
    student_list = world.call("GET", world.base + "/practices", world.student).json()["activities"]
    assert student_list[0]["title"] == "V1 Title"


def test_assessment_can_approve_results_at_and_m4_unreleased_adjustment(world):
    body = world.call("POST", world.base + "/assessments", world.primary, expected=201, json={}).json()
    path = f"{world.base}/assessments/{body['assessment_id']}"

    # results_at < closes_at rejected with 422 + Vietnamese message
    now = utcnow()
    bad = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        expected=422,
        json={
            "expected_revision": 1,
            "settings": assessment_settings(
                opens_at=now.isoformat(),
                closes_at=(now + timedelta(hours=2)).isoformat(),
                results_at=(now + timedelta(hours=1)).isoformat(),
            ),
            "questions": [],
        },
    ).json()
    assert "công bố" in bad["error"]["message"].lower()

    # can_approve preserved across GET/PUT/review/propose/decision/versions + audit on decide
    settings = assessment_settings()
    draft = world.call(
        "PUT",
        path + "/draft",
        world.primary,
        json={"expected_revision": 1, "settings": settings, "questions": [standard_question()]},
    ).json()
    assert draft["can_approve"] is True
    reviewed = world.call(
        "POST",
        path + "/questions/q1/review",
        world.primary,
        json={"expected_revision": draft["revision"]},
    ).json()
    assert reviewed["can_approve"] is True
    pending = world.call(
        "POST", path + "/propose", world.primary, json={"expected_revision": reviewed["revision"]}
    ).json()
    assert pending["can_approve"] is True
    assert pending["author_name"]
    published = world.call(
        "POST",
        path + "/decision",
        world.primary,
        json={"expected_revision": pending["revision"], "decision": "APPROVE", "reason": ""},
    ).json()
    assert published["can_approve"] is True
    next_v = world.call("POST", path + "/versions", world.primary, expected=201, json={}).json()
    assert next_v["can_approve"] is True

    # M4: SCORING_ADJUSTMENT before release does NOT emit analytics outbox event
    attempt, _ = start_attempt(world, path)
    submit_attempt(world, attempt, "b")
    adjust = world.call(
        "POST",
        f"{world.base}/activity-versions/{published['version_id']}/scoring-adjustments",
        world.assisting,
        expected=201,
        json={"question_id": "q1", "action": "VOID_QUESTION", "payload": {}, "reason": "Void"},
    ).json()
    world.call(
        "POST",
        f"/api/v1/scoring-adjustments/{adjust['id']}/decision",
        world.primary,
        json={"decision": "APPROVE", "reason": "Confirmed"},
    )
    with world.database.SessionLocal() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.event_type == "grade.revision.confirmed")
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "ASSESSMENT_PUBLISH_APPROVED")
            )
            >= 1
        )


def test_assignment_non_graded_version_and_ai_normalization(world):
    path, data = publish_assignment(world, policy={"max_versions": 2, "graded_version": "LATEST"})
    rev = data["revision"]
    u1, u2 = upload_pdf(world, path, rev), upload_pdf(world, path, rev)
    sub1 = submit_assignment(world, path, rev, u1["upload_id"])
    sub2 = submit_assignment(world, path, rev, u2["upload_id"])
    current_subs = world.call("GET", path, world.student).json()["submissions"]
    assert [s["is_graded_version"] for s in current_subs] == [False, True]
    assert sub2["is_graded_version"] is True

    # Grading non-graded version returns 409 NOT_GRADED_VERSION
    err = world.call(
        "POST",
        f"/api/v1/submissions/{sub1['id']}/grade",
        world.primary,
        expected=409,
        json={"expected_grade_version": 0, "score": 8, "feedback": "Ok"},
    ).json()
    assert "không phải phiên bản được chọn chấm" in err["error"]["message"]
    graded = world.call(
        "POST",
        f"/api/v1/submissions/{sub2['id']}/grade",
        world.primary,
        json={"expected_grade_version": 0, "score": 9, "feedback": "Good"},
    ).json()
    assert graded["score"] == 9

    # AI normalization handles blank distractors & validates T/F and short_answer
    normalized = normalize_ai_item_to_bank(
        {
            "item": {
                "type": "single_choice",
                "stem": "Câu hỏi?",
                "correct_answer": "Đúng",
                "distractors": [
                    {"text": " ", "misconception": "Blank"},
                    {"text": "Nhiễu", "misconception": "Nhầm dấu"},
                ],
                "explanation": "Giải thích",
            },
            "sources": [],
        }
    )
    opts_by_text = {opt["text"]: opt["id"] for opt in normalized["body_json"]["options"]}
    assert set(opts_by_text) == {"Đúng", "Nhiễu"}
    assert normalized["key_json"]["correct_option_id"] == opts_by_text["Đúng"]
    assert normalized["key_json"]["distractor_misconceptions"] == {opts_by_text["Nhiễu"]: "Nhầm dấu"}

    with pytest.raises(AppError):
        normalize_ai_item_to_bank(
            {
                "item": {
                    "type": "true_false_4",
                    "prompt": "TF?",
                    "statements": [{"text": "   ", "truth": True}],
                }
            }
        )
    with pytest.raises(AppError):
        normalize_ai_item_to_bank({"item": {"type": "short_answer", "prompt": "SA?"}})
