from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.db import utcnow, write_transaction
from app.common.errors import AppError
from app.common.idempotency import lookup_idempotency, payload_sha256, store_idempotency
from app.modules.bank import activities
from app.modules.bank.grading_engine import canonical_content_sha256, normalize_ai_item_to_bank
from app.modules.bank.models import ActivityKind, QuestionItem, QuestionOrigin


def _imported_item(session: Session, draft_id: UUID) -> QuestionItem | None:
    return session.scalar(select(QuestionItem).where(QuestionItem.ai_draft_id == draft_id))


def _replay(
    row: QuestionItem, class_id: UUID, school_id: UUID, request_hash: str
) -> tuple[UUID, bool]:
    if (row.class_id, row.school_id) != (class_id, school_id):
        raise AppError(409, "IDEMPOTENCY_PAYLOAD_MISMATCH")
    previous_hash = (row.ai_provenance_json or {}).get("import_payload_sha256")
    if previous_hash is not None and request_hash != previous_hash:
        raise AppError(409, "IDEMPOTENCY_PAYLOAD_MISMATCH")
    return row.id, False


def _upsert_imported_item_in_tx(
    session: Session,
    *,
    class_id: UUID,
    school_id: UUID,
    draft_id: UUID,
    approved_by: UUID,
    payload: dict[str, Any],
    topic_override: str = "",
    points_override: float | None = None,
) -> tuple[QuestionItem, bool]:
    request_hash = payload_sha256(payload)
    row = _imported_item(session, draft_id)
    if row is not None:
        _replay(row, class_id, school_id, request_hash)
        return row, False
    try:
        item = normalize_ai_item_to_bank(payload)
    except (ValueError, TypeError, AttributeError, KeyError):
        raise AppError(422) from None
    row = QuestionItem(
        class_id=class_id,
        school_id=school_id,
        origin=QuestionOrigin.AI,
        ai_draft_id=draft_id,
        topic=topic_override[:200] if topic_override else "",
        default_points=float(points_override) if points_override is not None else 1.0,
        ai_provenance_json={
            **payload["provenance"],
            "level": payload["level"],
            "sources": payload["sources"],
            "edited_after_generation": payload["edited_after_generation"],
            "import_payload_sha256": request_hash,
        },
        edited_after_generation=bool(payload.get("edited_after_generation", False)),
        reviewed_by=approved_by,
        created_by=approved_by,
        reviewed_at=utcnow(),
        **item,
    )
    session.add(row)
    session.flush()
    return row, True


def import_quiz_item(
    session: Session,
    class_id: UUID,
    school_id: UUID,
    draft_id: UUID,
    approved_by: UUID,
    payload: dict,
) -> tuple[UUID, bool]:
    request_hash = payload_sha256(payload)
    try:
        with write_transaction(session):
            row, created = _upsert_imported_item_in_tx(
                session,
                class_id=class_id,
                school_id=school_id,
                draft_id=draft_id,
                approved_by=approved_by,
                payload=payload,
            )
            return row.id, created
    except IntegrityError:
        row = _imported_item(session, draft_id)
        if row is None:
            raise
        return _replay(row, class_id, school_id, request_hash)


def get_bank_coverage(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    *,
    limit_recent_texts: int = 200,
) -> dict[str, Any]:
    rows = list(
        session.scalars(
            select(QuestionItem)
            .where(QuestionItem.school_id == school_id, QuestionItem.class_id == class_id)
            .order_by(desc(QuestionItem.created_at), desc(QuestionItem.id))
        )
    )
    by_type: dict[str, int] = {}
    by_topic_type_counts: dict[tuple[str, str], int] = {}
    recent_texts: list[dict[str, Any]] = []

    for idx, item in enumerate(rows):
        by_type[item.type] = by_type.get(item.type, 0) + 1
        key = (item.topic or "", item.type)
        by_topic_type_counts[key] = by_topic_type_counts.get(key, 0) + 1
        if idx < limit_recent_texts:
            parts = [item.prompt]
            if item.type == "true_false":
                parts.extend(
                    str(s.get("text") or "")
                    for s in (item.body_json or {}).get("statements", [])
                    if isinstance(s, dict)
                )
            recent_texts.append({"item_id": item.id, "text": " ".join(p for p in parts if p)})

    return {
        "school_id": school_id,
        "class_id": class_id,
        "total_items": len(rows),
        "by_type": by_type,
        "by_topic_type": [
            {"topic": topic, "type": qtype, "count": count}
            for (topic, qtype), count in sorted(by_topic_type_counts.items())
        ],
        "recent_texts": recent_texts,
    }


def _snapshot_question_from_bank_item(
    row: QuestionItem,
    meta: dict[str, Any],
    *,
    target_kind: str,
) -> dict[str, Any]:
    body = row.body_json or {}
    key_data = row.key_json or {}
    points = float(meta.get("points") or row.default_points or 1.0)
    topic = str(meta.get("topic") or row.topic or "")
    topic_path = str(meta.get("topic_path") or "")
    section_key = meta.get("section_key")
    group_id = meta.get("group_id")
    cognitive_level = meta.get("cognitive_level") or meta.get("level")
    if cognitive_level not in {"biet", "hieu", "van_dung"}:
        cognitive_level = None
    answer_format = meta.get("answer_format")
    lock_option_order = bool(meta.get("lock_option_order", False))

    if target_kind == ActivityKind.PRACTICE:
        q: dict[str, Any] = {
            "id": str(row.id),
            "type": row.type,
            "prompt": row.prompt,
            "explanation": row.explanation,
            "rubric": getattr(row, "rubric", "") or "",
            "modelAnswer": getattr(row, "model_answer", "") or "",
            "points": points,
            "topic": topic,
            "topicPath": topic_path,
            "isReviewed": True,
            "isAiProposed": True,
            "lockOptionOrder": lock_option_order,
        }
        if section_key:
            q["sectionKey"] = section_key
        if group_id:
            q["groupId"] = group_id
        if cognitive_level:
            q["cognitiveLevel"] = cognitive_level
        if answer_format:
            q["answerFormat"] = answer_format
        if row.source_ref_json:
            q["sourceRef"] = row.source_ref_json
        if body.get("blocks"):
            q["blocks"] = body["blocks"]
        if row.type == "single_choice":
            q["options"] = body.get("options", [])
            q["correctOptionId"] = key_data.get("correct_option_id", "")
        elif row.type == "multiple_choice":
            q["options"] = body.get("options", [])
            q["correctOptionIds"] = key_data.get("correct_option_ids", [])
        elif row.type == "true_false":
            truths = key_data.get("statement_truths") or {}
            q["statements"] = [
                {**stmt, "isCorrect": bool(truths.get(stmt["id"], False))}
                for stmt in body.get("statements", [])
            ]
        elif row.type == "short_essay":
            q["manualGradingRequired"] = True
        else:
            q["expectedAnswer"] = key_data.get("expected_answer", "")
            q["acceptedAnswers"] = key_data.get("accepted_answers", [])
            q["manualGradingRequired"] = bool(body.get("manual_grading_required", False))
        return q

    # ASSESSMENT format (matches assessment/schemas.py and grading_engine.py)
    q_ass: dict[str, Any] = {
        "id": str(row.id),
        "type": row.type,
        "prompt": row.prompt,
        "points": points,
        "explanation": row.explanation,
        "rubric": getattr(row, "rubric", "") or "",
        "model_answer": getattr(row, "model_answer", "") or "",
        "reviewed": True,
        "ai_proposed": True,
        "topic": topic,
        "topic_path": topic_path,
        "lock_option_order": lock_option_order,
    }
    if section_key:
        q_ass["section_key"] = section_key
    if group_id:
        q_ass["group_id"] = group_id
    if cognitive_level:
        q_ass["cognitive_level"] = cognitive_level
    if answer_format:
        q_ass["answer_format"] = answer_format
    if row.source_ref_json:
        q_ass["source"] = row.source_ref_json
    if body.get("blocks"):
        q_ass["blocks"] = body["blocks"]
    # Same complete shape as a teacher-authored question (assessment.schemas.Question
    # defaults), so the editor can always read an imported question back.
    q_ass.update(manual_grading_required=False, accepted_answers=[], tolerance=1e-6)
    if row.type == "single_choice":
        q_ass["options"] = body.get("options", [])
        q_ass["key"] = key_data.get("correct_option_id", "")
    elif row.type == "multiple_choice":
        q_ass["options"] = body.get("options", [])
        q_ass["key"] = key_data.get("correct_option_ids", [])
    elif row.type == "true_false":
        q_ass["statements"] = body.get("statements", [])
        q_ass["key"] = key_data.get("statement_truths", {})
    elif row.type == "short_essay":
        q_ass["key"] = None
        q_ass["manual_grading_required"] = True
    else:
        q_ass["key"] = key_data.get("expected_answer", "")
        q_ass["accepted_answers"] = key_data.get("accepted_answers", [])
        q_ass["tolerance"] = float(key_data.get("tolerance", 1e-6))
        q_ass["manual_grading_required"] = bool(body.get("manual_grading_required", False))
    return q_ass


def import_exam_paper(
    session: Session,
    class_id: UUID,
    school_id: UUID,
    idempotency_key: UUID,
    approved_by: UUID,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    scope_key = f"internal.exam_paper_import:{idempotency_key}"
    req_hash = payload_sha256(payload)
    target_kind = str(payload.get("target_kind") or ActivityKind.ASSESSMENT)
    now = utcnow()

    with write_transaction(session):
        existing = lookup_idempotency(session, scope_key, req_hash)
        if existing is not None:
            return dict(existing.response_body_json), False

        learning_item_ids: list[UUID] = []
        snapshot_questions: list[dict[str, Any]] = []
        for entry in payload.get("items") or []:
            item_payload = {
                "class_id": str(class_id),
                "school_id": str(school_id),
                "idempotency_key": str(entry["idempotency_key"]),
                "item": entry["item"],
                "level": entry["level"],
                "generated_by": entry["generated_by"],
                "approved_by": str(approved_by),
                "edited_after_generation": bool(entry["edited_after_generation"]),
                "provenance": entry["provenance"],
                "sources": entry["sources"],
            }
            bank_row, _ = _upsert_imported_item_in_tx(
                session,
                class_id=class_id,
                school_id=school_id,
                draft_id=UUID(str(entry["idempotency_key"])),
                approved_by=approved_by,
                payload=item_payload,
                topic_override=str(entry.get("topic") or payload.get("topic") or ""),
                points_override=entry.get("points"),
            )
            learning_item_ids.append(bank_row.id)
            snapshot_questions.append(
                _snapshot_question_from_bank_item(bank_row, entry, target_kind=target_kind)
            )

        activity, version = activities.create_activity(
            session, school_id, class_id, target_kind, approved_by
        )
        activity.title = str(payload.get("title") or "")[:255]
        activity.topic = str(payload.get("topic") or "")[:200]
        activity.code = str(payload.get("code") or "")[:64] or None

        settings_json: dict[str, Any] = {
            "title": activity.title,
            "topic": activity.topic,
            "code": str(payload.get("code") or ""),
            "duration_minutes": int(payload.get("duration_minutes") or 50),
            "exam_format": payload.get("exam_format") or "THPT_2025",
            "sections": list(payload.get("sections") or []),
            "question_groups": list(payload.get("question_groups") or []),
            "matrix_snapshot": list(payload.get("matrix_snapshot") or []),
            "scoring_rules": dict(payload.get("scoring_rules") or {"true_false_mode": "tiered_2025"}),
        }
        if payload.get("paper_header"):
            settings_json["paper_header"] = dict(payload["paper_header"])
        if target_kind == ActivityKind.ASSESSMENT:
            opens_at = now
            closes_at = now + timedelta(days=7)
            settings_json.update(
                opens_at=opens_at.isoformat(),
                closes_at=closes_at.isoformat(),
                results_at=closes_at.isoformat(),
                max_attempts=1,
                grading_policy="BEST",
            )

        version.content_snapshot_json = snapshot_questions
        version.settings_json = settings_json
        version.content_sha256 = canonical_content_sha256(snapshot_questions, settings_json)

        receipt = {
            "class_id": str(class_id),
            "school_id": str(school_id),
            "idempotency_key": str(idempotency_key),
            "activity_id": str(activity.id),
            "version_id": str(version.id),
            "target_kind": target_kind,
            "question_count": len(snapshot_questions),
            "learning_item_ids": [str(item_id) for item_id in learning_item_ids],
        }
        store_idempotency(session, scope_key, req_hash, 201, receipt)
        return receipt, True
