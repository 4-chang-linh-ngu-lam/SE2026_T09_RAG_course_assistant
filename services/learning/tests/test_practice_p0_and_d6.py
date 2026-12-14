import json
import time
from datetime import timedelta
from uuid import UUID, uuid4

import jwt
from conftest import (
    INTERNAL,
    assessment_settings,
    publish_assessment,
    start_attempt,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from app.common.outbox import OutboxEvent
from app.modules.assessment import service as assessment_service
from app.modules.assessment.models import AssessmentAttempt
from app.modules.bank.models import ActivityVersion
from app.modules.practice.models import PracticeAnswer


def _ai_assessment_policy_token(world):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    key_id = "ai-assessment-policy-test"
    issuer = "urn:lumi:service:ai"
    scope = "learning:assessment-policy:check"
    world.client.app.state.settings.service_jwt_identity = "learning"
    world.client.app.state.settings.service_jwt_expected_audience = "learning"
    world.client.app.state.settings.service_jwt_trusted_keys_json = json.dumps(
        {
            key_id: {
                "issuer": issuer,
                "subject": "ai",
                "public_key_pem": public_key,
                "audiences": ["learning"],
                "scopes": [scope],
            }
        }
    )
    now = int(time.time())
    return jwt.encode(
        {
            "iss": issuer,
            "sub": "ai",
            "aud": "learning",
            "scope": [scope],
            "token_type": "service",
            "iat": now,
            "exp": now + 120,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": key_id, "typ": "JWT"},
    )


def test_ai_assessment_policy_endpoint_uses_service_jwt_and_exact_class_d6(world):
    path, _ = publish_assessment(world)
    _, started = start_attempt(world, path)
    token = _ai_assessment_policy_token(world)
    endpoint = "/internal/v1/assessment-policy/check"
    headers = {"Authorization": f"Bearer {token}"}

    blocked = world.client.post(
        endpoint,
        headers=headers,
        json={
            "user_id": str(world.student.id),
            "classroom_id": str(world.core.class_id),
            "action": "AI_TUTOR",
        },
    )
    assert blocked.status_code == 200, blocked.text
    assert blocked.json() == {
        "policy": "BLOCK",
        "reason": "OFFICIAL_ASSESSMENT_IN_PROGRESS",
    }

    other_class = world.client.post(
        endpoint,
        headers=headers,
        json={
            "user_id": str(world.student.id),
            "classroom_id": str(world.core.other_class),
            "action": "AI_TUTOR",
        },
    )
    assert other_class.status_code == 200, other_class.text
    assert other_class.json() == {
        "policy": "ALLOW",
        "reason": "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS",
    }

    with world.database.SessionLocal() as session:
        attempt = session.get(AssessmentAttempt, UUID(started["attempt_id"]))
        assert attempt.status == "IN_PROGRESS"
        assert not assessment_service.ai_tutor_blocked_by_assessment(
            session,
            world.student.id,
            world.core.class_id,
            now=attempt.ends_at + timedelta(microseconds=1),
        )


def test_ai_assessment_policy_endpoint_fails_closed_without_service_jwt(world):
    endpoint = "/internal/v1/assessment-policy/check"
    payload = {
        "user_id": str(world.student.id),
        "classroom_id": str(world.core.class_id),
        "action": "AI_TUTOR",
    }
    assert world.client.post(endpoint, json=payload).status_code == 401


def test_short_essay_practice_self_check_and_rubric_isolation(world):
    rubric_secret = "RUBRIC_CHI_DANH_CHO_GV_CHAM_DIEM"
    model_sample = "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động ($v = s/t$)."
    essay_draft_id = str(uuid4())
    mcq_draft_id = str(uuid4())
    paper_id = str(uuid4())
    grant = world.document.grant

    paper_payload = {
        "class_id": str(world.core.class_id),
        "school_id": str(world.core.school_id),
        "idempotency_key": paper_id,
        "approved_by": str(world.primary.id),
        "target_kind": "PRACTICE",
        "title": "Luyện tập Tự luận + Trắc nghiệm",
        "topic": "Chuyển động",
        "scoring_rules": {"true_false_mode": "tiered_2025"},
        "items": [
            {
                "idempotency_key": mcq_draft_id,
                "level": "biet",
                "generated_by": "AI",
                "edited_after_generation": False,
                "points": 1.0,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": mcq_draft_id},
                "sources": [{"source_id": grant.source_id, "source_spans": [[0, 10]]}],
                "item": {
                    "type": "single_choice",
                    "stem": "Công thức tính vận tốc là gì?",
                    "correct_answer": "v = s / t",
                    "distractors": [{"text": "v = s * t", "misconception": "Nhân thay vì chia"}],
                    "explanation": "Vận tốc bằng quãng đường chia thời gian.",
                },
            },
            {
                "idempotency_key": essay_draft_id,
                "level": "hieu",
                "generated_by": "AI",
                "edited_after_generation": False,
                "points": 2.0,
                "provenance": {"job_id": str(uuid4()), "item_draft_id": essay_draft_id},
                "sources": [{"source_id": grant.source_id, "source_spans": [[0, 10]]}],
                "item": {
                    "type": "short_essay",
                    "stem": "Trình bày ý nghĩa của đại lượng vận tốc.",
                    "rubric": rubric_secret,
                    "model_answer": model_sample,
                },
            },
        ],
    }
    imported = world.call(
        "POST",
        "/internal/v1/exam-papers/import",
        expected=201,
        headers={**INTERNAL, "Idempotency-Key": paper_id},
        json=paper_payload,
    ).json()
    practice_path = f"{world.base}/practices/{imported['activity_id']}"
    editor = world.call("GET", practice_path + "/editor", world.primary).json()
    rev = int(editor["revision"])
    published = world.call(
        "POST", practice_path + "/publish", world.primary, json={"expected_revision": rev}
    ).json()
    assert published["published_version_id"]

    attempt = world.call(
        "POST", practice_path + "/attempts", world.student, expected=201, json={"intent": "start"}
    ).json()
    att_path = f"{practice_path}/attempts/{attempt['attempt_id']}"

    detail = world.call("GET", att_path, world.student).json()
    assert rubric_secret not in json.dumps(detail, ensure_ascii=False)
    assert model_sample not in json.dumps(detail, ensure_ascii=False)

    mcq_id = next(q["id"] for q in detail["questions"] if q["type"] == "single_choice")
    essay_id = next(q["id"] for q in detail["questions"] if q["type"] == "short_essay")
    mcq_opt = next(
        o["id"]
        for o in editor["editor"]["questions"][0]["options"]
        if o["text"] == "v = s / t"
    )
    mcq_fb = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": mcq_id, "answer": {"singleChoiceValue": mcq_opt}},
    ).json()
    assert mcq_fb["isCorrect"] is True

    essay_fb = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": essay_id, "answer": {"essayValue": "Vận tốc đo độ nhanh chậm."}},
    ).json()
    assert essay_fb["isCorrect"] is None
    assert essay_fb["isSelfCheck"] is True
    assert essay_fb["score"] is None
    assert essay_fb["maxScore"] == 2.0
    assert essay_fb["modelAnswer"] == model_sample
    assert rubric_secret not in json.dumps(essay_fb, ensure_ascii=False)

    # Self-check short_essay must not call AI explain-mistake (409).
    world.call(
        "POST",
        att_path + "/explain-mistake",
        world.student,
        expected=409,
        json={"question_id": essay_id},
    )

    finished = world.call("POST", att_path + "/finish", world.student, json={}).json()
    # short_essay excluded from score_percentage -> 1/1 gradable right = 100.0%
    assert finished["score"] == {"correct": 1, "total": 1, "percentage": 100.0}

    result = world.call("GET", att_path + "/result", world.student).json()
    assert result["gradableCount"] == 1
    assert result["selfCheckCount"] == 1
    assert result["score"]["percentage"] == 100.0
    assert rubric_secret not in json.dumps(result, ensure_ascii=False)
    essay_res = next(q for q in result["questions"] if q["id"] == essay_id)
    assert essay_res["isSelfCheck"] is True
    assert essay_res["isCorrect"] is None
    assert essay_res["modelAnswer"] == model_sample

    with world.database.SessionLocal() as session:
        event = session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "practice.attempt.completed")
        )
        assert event is not None
        assert event.payload_json["gradable_count"] == 1
        assert event.payload_json["self_check_count"] == 1
        assert len(event.payload_json["question_outcomes"]) == 1
        assert event.payload_json["question_outcomes"][0]["question_id"] == mcq_id


def test_assessment_released_short_essay_never_leaks_rubric(world, monkeypatch):
    from datetime import timedelta

    from app.common.db import utcnow
    from app.modules.appeals import service as appeals
    from app.modules.grading import service as grading

    rubric_secret = "RUBRIC_NOI_BO_GIAO_VIEN_VA_THANG_DIEM"
    model_sample = "Nêu đúng hiện tượng khúc xạ tia sáng."
    questions = [
        {
            "id": "q-essay",
            "type": "short_essay",
            "prompt": "Giải thích hiện tượng khúc xạ ánh sáng.",
            "points": 3,
            "rubric": rubric_secret,
            "model_answer": model_sample,
        }
    ]
    settings = assessment_settings()
    settings["results_at"] = settings["closes_at"]
    ass_path, _ = publish_assessment(world, questions=questions, settings=settings)
    att_path, _ = start_attempt(world, ass_path)
    world.call(
        "PUT",
        att_path + "/answers",
        world.student,
        json={"expected_revision": 0, "answers": {"q-essay": {"value": "Tia sáng đổi hướng."}}},
    )
    world.call(
        "POST",
        att_path + "/submit",
        world.student,
        json={"expected_revision": 1, "operation_id": str(uuid4())},
    )
    world.call(
        "POST",
        f"{att_path}/grade",
        world.primary,
        json={"expected_grade_version": 1, "scores": {"q-essay": 2.5}, "feedback": "Tốt"},
    )
    later = utcnow() + timedelta(hours=2)
    monkeypatch.setattr(grading, "utcnow", lambda: later)
    monkeypatch.setattr(appeals, "utcnow", lambda: later)
    world.call(
        "POST",
        ass_path + "/release-results",
        world.primary,
        json={},
    )
    res = world.call("GET", att_path + "/result", world.student).json()
    assert rubric_secret not in json.dumps(res, ensure_ascii=False)
    assert res["questions"][0]["released_solution"] == model_sample


def test_practice_partial_credit_and_first_check_retry_analytics(world):
    entry = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "Partial Credit & Analytics", "topic": "Sóng"},
    ).json()
    practice_path = f"{world.base}/practices/{entry['practice_id']}"
    questions = [
        {
            "id": "tf4",
            "type": "true_false",
            "prompt": "Xét 4 mệnh đề sau:",
            "points": 1.0,
            "isReviewed": True,
            "statements": [
                {"id": "s1", "text": "M1", "isCorrect": True},
                {"id": "s2", "text": "M2", "isCorrect": True},
                {"id": "s3", "text": "M3", "isCorrect": False},
                {"id": "s4", "text": "M4", "isCorrect": False},
            ],
        },
        {
            "id": "mc1",
            "type": "multiple_choice",
            "prompt": "Chọn 2 đáp án đúng:",
            "points": 1.0,
            "isReviewed": True,
            "options": [
                {"id": "a", "text": "A"},
                {"id": "b", "text": "B"},
                {"id": "c", "text": "C"},
            ],
            "correctOptionIds": ["a", "b"],
        },
    ]
    saved = world.call(
        "PUT",
        practice_path + "/draft",
        world.primary,
        json={"expected_revision": 1, "questions": questions},
    ).json()
    rev = int(saved["revision"])
    for q in questions:
        reviewed = world.call(
            "POST",
            f"{practice_path}/questions/{q['id']}/review",
            world.primary,
            json={"expected_revision": rev, "approved": True},
        ).json()
        rev = int(reviewed["revision"])
    with world.database.SessionLocal.begin() as session:
        ver = session.get(ActivityVersion, UUID(saved["editor"]["versionId"]))
        ver.settings_json = {
            **ver.settings_json,
            "scoring_rules": {"true_false_mode": "tiered_2025", "multiple_choice_partial": True},
        }
    world.call(
        "POST",
        practice_path + "/publish",
        world.primary,
        json={"expected_revision": rev},
    )
    att = world.call(
        "POST", practice_path + "/attempts", world.student, expected=201, json={"intent": "start"}
    ).json()
    att_path = f"{practice_path}/attempts/{att['attempt_id']}"

    # Check 1 (partial on both: 2/4 on tf4 = 0.25; 1/2 on mc1 = 0.5)
    fb_tf_1 = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": "tf4", "answer": {"trueFalseValues": {"s1": True, "s2": True, "s3": True, "s4": True}}},
    ).json()
    assert fb_tf_1["isCorrect"] is False
    assert fb_tf_1["score"] == 0.25
    assert fb_tf_1["checkCount"] == 1
    assert "0.25/1" in fb_tf_1["feedbackTitle"]

    fb_mc_1 = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": "mc1", "answer": {"multipleChoiceValues": ["a"]}},
    ).json()
    assert fb_mc_1["isCorrect"] is False
    assert fb_mc_1["score"] == 0.5
    assert fb_mc_1["checkCount"] == 1

    # Check 2 (retry to 100%)
    fb_tf_2 = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": "tf4", "answer": {"trueFalseValues": {"s1": True, "s2": True, "s3": False, "s4": False}}},
    ).json()
    assert fb_tf_2["isCorrect"] is True
    assert fb_tf_2["score"] == 1.0
    assert fb_tf_2["checkCount"] == 2

    fb_mc_2 = world.call(
        "POST",
        att_path + "/check",
        world.student,
        json={"question_id": "mc1", "answer": {"multipleChoiceValues": ["a", "b"]}},
    ).json()
    assert fb_mc_2["isCorrect"] is True
    assert fb_mc_2["score"] == 1.0

    done = world.call("POST", att_path + "/finish", world.student, json={}).json()
    assert done["score"] == {"correct": 2, "total": 2, "percentage": 100.0}

    with world.database.SessionLocal() as session:
        rows = {
            r.question_id: r
            for r in session.scalars(select(PracticeAnswer)).all()
        }
        assert rows["tf4"].check_count == 2
        assert rows["tf4"].first_check_correct is False
        assert float(rows["tf4"].first_check_score) == 0.25
        assert rows["mc1"].check_count == 2
        assert rows["mc1"].first_check_correct is False
        assert float(rows["mc1"].first_check_score) == 0.5
        event = session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "practice.attempt.completed")
        )
        assert event.payload_json["score_percentage"] == 100.0
        assert event.payload_json["first_check_correct_count"] == 0
        assert event.payload_json["first_check_score_percentage"] == 37.5


def test_d6_lock_metadata_and_blocks_practice_check_and_explain(world):
    lock_url = (
        f"/internal/v1/assessment-lock?user_id={world.student.id}&school_id={world.core.school_id}"
    )
    free = world.call("GET", lock_url, headers=INTERNAL).json()
    assert free["active_official_assessment"] is False
    assert free["active_assessment_title"] is None

    # Create Practice & record one wrong check before starting an official Assessment
    entry = world.call(
        "POST",
        world.base + "/practices",
        world.primary,
        expected=201,
        json={"title": "Luyện tập trước thi", "topic": "Đại số"},
    ).json()
    practice_path = f"{world.base}/practices/{entry['practice_id']}"
    saved = world.call(
        "PUT",
        practice_path + "/draft",
        world.primary,
        json={
            "expected_revision": 1,
            "questions": [
                {
                    "id": "q-alg",
                    "type": "single_choice",
                    "prompt": "2 + 2 = ?",
                    "points": 1,
                    "options": [{"id": "a", "text": "4"}, {"id": "b", "text": "5"}],
                    "correctOptionId": "a",
                }
            ],
        },
    ).json()
    reviewed = world.call(
        "POST",
        practice_path + "/questions/q-alg/review",
        world.primary,
        json={"expected_revision": int(saved["revision"]), "approved": True},
    ).json()
    world.call(
        "POST", practice_path + "/publish", world.primary, json={"expected_revision": int(reviewed["revision"])}
    )
    patt = world.call(
        "POST", practice_path + "/attempts", world.student, expected=201, json={"intent": "start"}
    ).json()
    patt_path = f"{practice_path}/attempts/{patt['attempt_id']}"
    world.call(
        "POST",
        patt_path + "/check",
        world.student,
        json={"question_id": "q-alg", "answer": {"singleChoiceValue": "b"}},
    )

    # Start official Assessment with a distinct title -> internal lock exposes title & blocks Practice check/explain
    ass_path, _ = publish_assessment(
        world,
        settings=assessment_settings(title="Kiểm tra Giữa kỳ Vật lí 8"),
    )
    start_attempt(world, ass_path)

    locked = world.call("GET", lock_url, headers=INTERNAL).json()
    assert locked["active_official_assessment"] is True
    assert locked["active_assessment_id"] == ass_path.rsplit("/", 1)[-1]
    assert locked["active_assessment_title"] == "Kiểm tra Giữa kỳ Vật lí 8"

    chk_err = world.call(
        "POST",
        patt_path + "/check",
        world.student,
        expected=403,
        json={"question_id": "q-alg", "answer": {"singleChoiceValue": "a"}},
    ).json()
    assert chk_err["error"]["code"] == "ASSESSMENT_LOCK_ACTIVE"
    assert "Kiểm tra Giữa kỳ Vật lí 8" in chk_err["error"]["message"]

    exp_err = world.call(
        "POST",
        patt_path + "/explain-mistake",
        world.student,
        expected=403,
        json={"question_id": "q-alg"},
    ).json()
    assert exp_err["error"]["code"] == "ASSESSMENT_LOCK_ACTIVE"
    assert "Kiểm tra Giữa kỳ Vật lí 8" in exp_err["error"]["message"]
