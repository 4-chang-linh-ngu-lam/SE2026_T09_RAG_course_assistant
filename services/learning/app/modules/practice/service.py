import copy
import math
from datetime import UTC
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.common.db import ensure_utc, transaction, utcnow, write_transaction
from app.common.errors import AppError
from app.common.outbox import record_learning_notification, record_outbox_event
from app.integrations.ai_client import AiPort
from app.integrations.core_client import CurrentUser
from app.integrations.document_client import DocumentPort, GrantSnapshot
from app.integrations.document_client import optional_grants as _optional_grants
from app.modules.assessment import service as assessment_service
from app.modules.bank.grading_engine import (
    canonical_content_sha256,
    check_option_bindings,
    check_visual_blocks,
    grade_question,
    mask_current_source,
    normalize_question_type,
    strip_answer_keys,
    validate_thpt_short_answer_format,
    with_visible_blocks,
)
from app.modules.bank.models import (
    Activity,
    ActivityKind,
    ActivityVersion,
    QuestionItem,
    VersionStatus,
)
from app.modules.practice.models import PracticeAnswer, PracticeAttempt, PracticeAttemptStatus


def _bank_item_to_practice_question(item: QuestionItem) -> dict[str, Any]:
    body = item.body_json or {}
    key = item.key_json or {}
    base: dict[str, Any] = {
        "id": str(item.id),
        "type": item.type,
        "prompt": item.prompt,
        "explanation": item.explanation,
        "rubric": item.rubric,
        "modelAnswer": item.model_answer,
        "points": float(item.default_points),
        "topic": item.topic,
        "isReviewed": True,
        "isAiProposed": item.origin == "AI",
    }
    if item.source_ref_json:
        base["sourceRef"] = item.source_ref_json
    if body.get("blocks"):
        base["blocks"] = body["blocks"]
    if item.type == "single_choice":
        base["options"] = body.get("options", [])
        base["correctOptionId"] = key.get("correct_option_id", "")
        if key.get("distractor_misconceptions"):
            base["distractorMisconceptions"] = key["distractor_misconceptions"]
    elif item.type == "multiple_choice":
        base["options"] = body.get("options", [])
        base["correctOptionIds"] = key.get("correct_option_ids", [])
    elif item.type == "true_false":
        truths = key.get("statement_truths") or {}
        base["statements"] = [
            {**stmt, "isCorrect": bool(truths.get(stmt["id"], False))}
            for stmt in body.get("statements", [])
        ]
    elif item.type == "short_essay":
        base["manualGradingRequired"] = True
    else:
        base["expectedAnswer"] = key.get("expected_answer", "")
        base["acceptedAnswers"] = key.get("accepted_answers", [])
        base["manualGradingRequired"] = bool(body.get("manual_grading_required", False))
    return base


def _sanitize_editor_question(q: dict[str, Any]) -> dict[str, Any]:
    qtype = normalize_question_type(str(q.get("type", "")))
    qid = str(q.get("id") or f"q-{uuid4().hex[:12]}")
    cleaned = dict(q)
    cleaned["id"] = qid
    cleaned["type"] = qtype
    cleaned["prompt"] = str(q.get("prompt") or "")
    raw_points = q.get("points")
    if raw_points is None or raw_points == "":
        points = 1.0
    elif isinstance(raw_points, bool):
        raise AppError(422, "INVALID_POINTS")
    else:
        try:
            points = float(raw_points)
        except (TypeError, ValueError):
            raise AppError(422, "INVALID_POINTS") from None
    if not math.isfinite(points) or points <= 0 or points > 9999.99:
        raise AppError(422, "INVALID_POINTS")
    cleaned["points"] = points
    cleaned["isReviewed"] = bool(q.get("isReviewed", False))
    if isinstance(cleaned.get("blocks"), list):
        cleaned["blocks"] = check_visual_blocks(cleaned["blocks"])  # 422 on a bad visual
    if qtype in {"single_choice", "multiple_choice"}:
        raw_opts = cleaned.get("options") or []
        if not isinstance(raw_opts, list):
            raise AppError(422, "INVALID_OPTIONS")
        cleaned["options"] = [dict(opt) for opt in raw_opts if isinstance(opt, dict)]
    elif qtype == "true_false":
        raw_stmts = cleaned.get("statements") or []
        if not isinstance(raw_stmts, list) or len(raw_stmts) > 4:
            raise AppError(422, "INVALID_STATEMENTS")
        cleaned["statements"] = [dict(stmt) for stmt in raw_stmts if isinstance(stmt, dict)]
    check_option_bindings(
        cleaned.get("blocks"), [opt.get("id") for opt in cleaned.get("options") or []]
    )
    return cleaned


def _validate_practice_question(q: dict[str, Any]) -> None:
    if not str(q.get("prompt") or "").strip():
        raise AppError(422, "INVALID_QUESTION_KEY")
    raw_points = q.get("points")
    try:
        points = float(raw_points)
    except (TypeError, ValueError):
        raise AppError(422, "INVALID_POINTS") from None
    if isinstance(raw_points, bool) or not math.isfinite(points) or points <= 0 or points > 9999.99:
        raise AppError(422, "INVALID_POINTS")
    qtype = normalize_question_type(str(q.get("type", "")))
    if qtype in {"single_choice", "multiple_choice"}:
        options = q.get("options") or []
        if not isinstance(options, list) or len(options) < 2:
            raise AppError(422, "INVALID_OPTIONS")
        option_ids: list[str] = []
        for opt in options:
            if not isinstance(opt, dict) or not str(opt.get("text") or "").strip():
                raise AppError(422, "INVALID_OPTIONS")
            oid = str(opt.get("id") or "")
            if not oid:
                raise AppError(422, "INVALID_OPTIONS")
            option_ids.append(oid)
        if len(set(option_ids)) != len(option_ids):
            raise AppError(422, "INVALID_OPTIONS")
        option_set = set(option_ids)
        if qtype == "single_choice":
            if str(q.get("correctOptionId") or "") not in option_set:
                raise AppError(422, "INVALID_QUESTION_KEY")
        else:
            corrects = q.get("correctOptionIds") or []
            if (
                not isinstance(corrects, list)
                or len(corrects) < 2
                or len(set(corrects)) != len(corrects)
                or not all(isinstance(c, str) and c in option_set for c in corrects)
            ):
                raise AppError(422, "INVALID_QUESTION_KEY")
    elif qtype == "true_false":
        statements = q.get("statements") or []
        if not isinstance(statements, list) or not (1 <= len(statements) <= 4):
            raise AppError(422, "INVALID_STATEMENTS")
        stmt_ids: list[str] = []
        for stmt in statements:
            if (
                not isinstance(stmt, dict)
                or not str(stmt.get("text") or "").strip()
                or not isinstance(stmt.get("isCorrect"), bool)
            ):
                raise AppError(422, "INVALID_STATEMENTS")
            sid = str(stmt.get("id") or "")
            if not sid:
                raise AppError(422, "INVALID_STATEMENTS")
            stmt_ids.append(sid)
        if len(set(stmt_ids)) != len(stmt_ids):
            raise AppError(422, "INVALID_STATEMENTS")
    elif qtype == "short_essay":
        return
    else:
        expected_answer = str(q.get("expectedAnswer") or "").strip()
        if not bool(q.get("manualGradingRequired")) and not expected_answer:
            raise AppError(422, "INVALID_QUESTION_KEY")
        answer_fmt = q.get("answerFormat") or q.get("answer_format")
        if (
            answer_fmt == "thpt_4char_numeric"
            and not bool(q.get("manualGradingRequired"))
            and not validate_thpt_short_answer_format(expected_answer)
        ):
            raise AppError(422, "INVALID_QUESTION_KEY")


def _get_activity(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    activity_id: UUID,
    kind: str | None = None,
    *,
    lock: bool = False,
) -> Activity:
    stmt = select(Activity).where(
        Activity.id == activity_id,
        Activity.school_id == school_id,
        Activity.class_id == class_id,
    )
    if kind is not None:
        stmt = stmt.where(Activity.kind == kind)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    activity = session.scalar(stmt)
    if activity is None:
        raise AppError(404)
    return activity


def _get_version(session: Session, version_id: UUID, *, for_update: bool = False) -> ActivityVersion:
    stmt = select(ActivityVersion).where(ActivityVersion.id == version_id)
    if for_update:
        stmt = stmt.with_for_update()
    version = session.scalar(stmt)
    if version is None:
        raise AppError(404)
    return version


def _available_sources(grants: GrantSnapshot | None) -> list[dict[str, Any]]:
    if grants is None:
        return []
    return [
        {
            "id": str(g.document_id),
            "title": g.title or f"Tài liệu {str(g.document_id)[:8]}",
            "version": int(g.version_number or 1),
            "isReady": True,
            "documentVersionId": str(g.document_version_id),
            "sourceId": g.source_id,
            "accessScope": g.access_scope,
        }
        for g in grants.grants
    ]


def _editor_snapshot(
    activity: Activity,
    version: ActivityVersion,
    *,
    class_name: str,
    grants: GrantSnapshot | None,
) -> dict[str, Any]:
    questions = list(version.content_snapshot_json or [])
    reviewed_count = sum(1 for q in questions if bool(q.get("isReviewed")))
    is_draft = version.status == VersionStatus.DRAFT
    can_publish = bool(is_draft and questions and reviewed_count == len(questions))
    settings = version.settings_json if isinstance(version.settings_json, dict) else {}
    draft_title = str(settings["title"]) if "title" in settings else activity.title
    draft_topic = str(settings["topic"]) if "topic" in settings else activity.topic
    return {
        "editor": {
            "practiceId": str(activity.id),
            "classId": str(activity.class_id),
            "className": class_name or str(activity.class_id),
            "title": draft_title,
            "topic": draft_topic,
            "versionLabel": f"Phiên bản {version.version_number} ({'Bản nháp' if is_draft else 'Đã công bố'})",
            "versionId": str(version.id),
            "currentVersionNumber": version.version_number,
            "isDraft": is_draft,
            "questions": questions,
            "reviewedCount": reviewed_count,
            "totalQuestions": len(questions),
            "canPublish": can_publish,
            "availableClassSources": _available_sources(grants),
        },
        "revision": str(version.revision),
        "defaultPoints": 1,
        "questionTypes": ["single_choice", "multiple_choice", "true_false", "short_answer", "short_essay"],
    }


def list_class_activities(
    session: Session, school_id: UUID, class_id: UUID, *, kind: str | None = None
) -> list[dict[str, Any]]:
    stmt = (
        select(Activity)
        .where(Activity.school_id == school_id, Activity.class_id == class_id)
        .order_by(desc(Activity.updated_at))
    )
    if kind:
        stmt = stmt.where(Activity.kind == kind)
    rows = list(session.scalars(stmt))
    items: list[dict[str, Any]] = []
    for act in rows:
        ver_id = act.draft_version_id or act.current_version_id
        ver = session.get(ActivityVersion, ver_id) if ver_id else None
        status = "PUBLISHED"
        if ver is not None:
            if ver.status == VersionStatus.PENDING_APPROVAL:
                status = "PENDING_APPROVAL"
            elif ver.status == VersionStatus.DRAFT and act.current_version_id is None:
                status = "DRAFT"
        due_label = ""
        if ver and isinstance(ver.settings_json, dict):
            due_label = str(ver.settings_json.get("due_at") or ver.settings_json.get("closes_at") or "")
        edit_href = (
            f"/teacher/classes/{class_id}/practice/{act.id}/edit"
            if act.kind == ActivityKind.PRACTICE
            else f"/teacher/classes/{class_id}/assessments/{act.id}/edit"
            if act.kind == ActivityKind.ASSESSMENT
            else f"/teacher/classes/{class_id}/assignments/{act.id}/edit"
        )
        items.append(
            {
                "id": str(act.id),
                "classId": str(act.class_id),
                "resourceId": str(act.id),
                "title": act.title or "Bản nháp chưa đặt tên",
                "type": act.kind,
                "topic": act.topic,
                "status": status,
                "dueOrTimeLabel": due_label or "Không giới hạn",
                "editHref": edit_href,
            }
        )
    return items


def list_question_bank(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    *,
    origin: str | None = None,
    qtype: str | None = None,
    topic: str | None = None,
) -> list[dict[str, Any]]:
    stmt = (
        select(QuestionItem)
        .where(QuestionItem.school_id == school_id, QuestionItem.class_id == class_id)
        .order_by(desc(QuestionItem.created_at))
    )
    if origin:
        stmt = stmt.where(QuestionItem.origin == origin)
    if qtype:
        stmt = stmt.where(QuestionItem.type == normalize_question_type(qtype))
    if topic:
        stmt = stmt.where(QuestionItem.topic == topic)
    return [
        {
            "id": str(row.id),
            "type": row.type,
            "prompt": row.prompt,
            "topic": row.topic,
            "origin": row.origin,
            "ai_draft_id": str(row.ai_draft_id) if row.ai_draft_id else None,
            "reviewed_by": str(row.reviewed_by),
            "reviewed_at": ensure_utc(row.reviewed_at).isoformat(),
            "question": _bank_item_to_practice_question(row),
        }
        for row in session.scalars(stmt)
    ]


def create_practice(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    actor: CurrentUser,
    title: str,
    topic: str,
) -> dict[str, Any]:
    with transaction(session):
        activity = Activity(
            school_id=school_id,
            class_id=class_id,
            kind=ActivityKind.PRACTICE,
            title=title.strip(),
            topic=topic.strip(),
            created_by=actor.id,
        )
        session.add(activity)
        session.flush()
        version = ActivityVersion(
            activity_id=activity.id,
            version_number=1,
            status=VersionStatus.DRAFT,
            revision=1,
            content_snapshot_json=[],
            settings_json={},
            created_by=actor.id,
        )
        session.add(version)
        session.flush()
        activity.draft_version_id = version.id
    return {
        "practice_id": str(activity.id),
        "version_id": str(version.id),
        "revision": 1,
        "edit_href": f"/teacher/classes/{class_id}/practice/{activity.id}/edit",
    }


async def load_practice_editor(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    class_name: str,
    document: DocumentPort,
    correlation_id: str,
    owner_user_id: UUID | None = None,
) -> dict[str, Any]:
    activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
    ver_id = activity.draft_version_id or activity.current_version_id
    if ver_id is None:
        raise AppError(404)
    version = _get_version(session, ver_id)
    grants = await _optional_grants(
        document, class_id, school_id, correlation_id, owner_user_id=owner_user_id
    )
    return _editor_snapshot(activity, version, class_name=class_name, grants=grants)


async def save_practice_draft(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    expected_revision: int,
    title: str | None,
    topic: str | None,
    questions: list[dict[str, Any]],
    class_name: str,
    document: DocumentPort,
    correlation_id: str,
    owner_user_id: UUID | None = None,
) -> dict[str, Any]:
    with transaction(session):
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        if activity.draft_version_id is None:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        version = _get_version(session, activity.draft_version_id, for_update=True)
        if version.status != VersionStatus.DRAFT:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        if version.revision != expected_revision:
            raise AppError(409, "REVISION_CONFLICT")
        settings = dict(version.settings_json or {})
        if title is not None:
            cleaned_title = title.strip()
            settings["title"] = cleaned_title
            if activity.current_version_id is None:
                activity.title = cleaned_title
        if topic is not None:
            cleaned_topic = topic.strip()
            settings["topic"] = cleaned_topic
            if activity.current_version_id is None:
                activity.topic = cleaned_topic
        version.settings_json = settings
        cleaned = [_sanitize_editor_question(q) for q in questions]
        previous = {q["id"]: q for q in version.content_snapshot_json}
        if len({q["id"] for q in cleaned}) != len(cleaned):
            raise AppError(422)
        for question in cleaned:
            old = previous.get(question["id"], {})
            question["isReviewed"] = old.get("isReviewed", False) and (
                {k: v for k, v in question.items() if k != "isReviewed"}
                == {k: v for k, v in old.items() if k != "isReviewed"}
            )
        version.content_snapshot_json = cleaned
        version.revision += 1
        version.updated_at = utcnow()
        activity.updated_at = utcnow()
    grants = await _optional_grants(
        document, class_id, school_id, correlation_id, owner_user_id=owner_user_id
    )
    snap = _editor_snapshot(activity, version, class_name=class_name, grants=grants)
    snap["saved_at"] = utcnow().isoformat()
    snap["reviewed_count"] = snap["editor"]["reviewedCount"]
    snap["can_publish"] = snap["editor"]["canPublish"]
    return snap


async def attach_bank_items(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    expected_revision: int,
    learning_item_ids: list[UUID],
    class_name: str,
    document: DocumentPort,
    correlation_id: str,
    owner_user_id: UUID | None = None,
) -> dict[str, Any]:
    with transaction(session):
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        if activity.draft_version_id is None:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        version = _get_version(session, activity.draft_version_id, for_update=True)
        if version.status != VersionStatus.DRAFT:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        if version.revision != expected_revision:
            raise AppError(409, "REVISION_CONFLICT")
        items = list(
            session.scalars(
                select(QuestionItem).where(
                    QuestionItem.id.in_(learning_item_ids),
                    QuestionItem.school_id == school_id,
                    QuestionItem.class_id == class_id,
                )
            )
        )
        if len(items) != len(set(learning_item_ids)):
            raise AppError(404)
        by_id = {item.id: item for item in items}
        current = list(version.content_snapshot_json or [])
        existing_ids = {str(q.get("id")) for q in current}
        for item_id in learning_item_ids:
            if str(item_id) not in existing_ids:
                current.append(_bank_item_to_practice_question(by_id[item_id]))
                existing_ids.add(str(item_id))
        version.content_snapshot_json = current
        version.revision += 1
        version.updated_at = utcnow()
    grants = await _optional_grants(
        document, class_id, school_id, correlation_id, owner_user_id=owner_user_id
    )
    return _editor_snapshot(activity, version, class_name=class_name, grants=grants)


async def review_practice_question(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    question_id: str,
    expected_revision: int,
    approved: bool,
    class_name: str,
    document: DocumentPort,
    correlation_id: str,
    owner_user_id: UUID | None = None,
) -> dict[str, Any]:
    with transaction(session):
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        if activity.draft_version_id is None:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        version = _get_version(session, activity.draft_version_id, for_update=True)
        if version.status != VersionStatus.DRAFT:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        if version.revision != expected_revision:
            raise AppError(409, "REVISION_CONFLICT")
        found = False
        updated_questions = []
        for q in list(version.content_snapshot_json or []):
            if str(q.get("id")) == question_id:
                found = True
                if approved:
                    _validate_practice_question(q)
                updated_questions.append({**q, "isReviewed": approved})
            else:
                updated_questions.append(q)
        if not found:
            raise AppError(404)
        version.content_snapshot_json = updated_questions
        version.revision += 1
        version.updated_at = utcnow()
    grants = await _optional_grants(
        document, class_id, school_id, correlation_id, owner_user_id=owner_user_id
    )
    snap = _editor_snapshot(activity, version, class_name=class_name, grants=grants)
    snap["reviewed_count"] = snap["editor"]["reviewedCount"]
    snap["can_publish"] = snap["editor"]["canPublish"]
    return snap


def publish_practice(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    expected_revision: int,
    actor: CurrentUser,
) -> dict[str, Any]:
    with transaction(session):
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        if activity.draft_version_id is None:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        version = _get_version(session, activity.draft_version_id, for_update=True)
        if version.status != VersionStatus.DRAFT:
            raise AppError(409, "ASSESSMENT_ALREADY_PUBLISHED")
        if version.revision != expected_revision:
            raise AppError(409, "REVISION_CONFLICT")
        questions = list(version.content_snapshot_json or [])
        if not questions:
            raise AppError(422, "NO_QUESTIONS")
        # Rule D1: 100% of questions must be reviewed by teacher before publishing.
        if any(not bool(q.get("isReviewed")) for q in questions):
            raise AppError(422, "UNREVIEWED_QUESTIONS")
        for q in questions:
            _validate_practice_question(q)
        settings = version.settings_json if isinstance(version.settings_json, dict) else {}
        if "title" in settings:
            activity.title = str(settings["title"])
        if "topic" in settings:
            activity.topic = str(settings["topic"])
        now = utcnow()
        if activity.current_version_id is not None:
            prev = _get_version(session, activity.current_version_id, for_update=True)
            prev.status = VersionStatus.SUPERSEDED
        version.status = VersionStatus.PUBLISHED
        version.content_sha256 = canonical_content_sha256(questions, version.settings_json or {})
        version.published_by = actor.id
        version.published_at = now
        version.revision += 1
        activity.current_version_id = version.id
        activity.draft_version_id = None
        activity.updated_at = now
        record_outbox_event(
            session,
            event_type="activity.version.published",
            aggregate_type="activity",
            aggregate_id=activity.id,
            aggregate_version=version.version_number,
            payload_json={
                "school_id": str(school_id),
                "class_id": str(class_id),
                "activity_id": str(activity.id),
                "kind": ActivityKind.PRACTICE,
                "version_number": version.version_number,
                "published_at": now.isoformat(),
            },
        )
        record_learning_notification(
            session,
            event_type="PRACTICE_PUBLISHED",
            school_id=school_id,
            class_id=class_id,
            resource_type="activity",
            resource_id=activity.id,
        )
    return {
        "success": True,
        "practice_id": str(activity.id),
        "published_version_id": str(version.id),
        "version_number": version.version_number,
    }


def create_next_practice_version(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    actor: CurrentUser,
) -> dict[str, Any]:
    with write_transaction(session):
        activity = _get_activity(
            session, school_id, class_id, practice_id, ActivityKind.PRACTICE, lock=True
        )
        if activity.draft_version_id is not None:
            existing = _get_version(session, activity.draft_version_id)
            return {
                "version_id": str(existing.id),
                "version_number": existing.version_number,
                "revision": existing.revision,
            }
        if activity.current_version_id is None:
            raise AppError(404)
        current = _get_version(session, activity.current_version_id)
        settings = copy.deepcopy(current.settings_json or {})
        settings.setdefault("title", activity.title)
        settings.setdefault("topic", activity.topic)
        new_ver = ActivityVersion(
            activity_id=activity.id,
            version_number=current.version_number + 1,
            status=VersionStatus.DRAFT,
            revision=1,
            content_snapshot_json=copy.deepcopy(current.content_snapshot_json or []),
            settings_json=settings,
            created_by=actor.id,
        )
        session.add(new_ver)
        session.flush()
        activity.draft_version_id = new_ver.id
    return {
        "version_id": str(new_ver.id),
        "version_number": new_ver.version_number,
        "revision": 1,
    }


def list_student_practices(
    session: Session, *, school_id: UUID, class_id: UUID, student_id: UUID
) -> dict[str, Any]:
    activities = list(
        session.scalars(
            select(Activity)
            .where(
                Activity.school_id == school_id,
                Activity.class_id == class_id,
                Activity.kind == ActivityKind.PRACTICE,
                Activity.current_version_id.is_not(None),
            )
            .order_by(desc(Activity.updated_at))
        )
    )
    attempts = list(
        session.scalars(
            select(PracticeAttempt)
            .where(
                PracticeAttempt.school_id == school_id,
                PracticeAttempt.class_id == class_id,
                PracticeAttempt.student_id == student_id,
            )
            .order_by(desc(PracticeAttempt.started_at))
        )
    )
    attempts_by_act: dict[UUID, list[PracticeAttempt]] = {}
    for att in attempts:
        attempts_by_act.setdefault(att.activity_id, []).append(att)

    items = []
    history_all = []
    for act in activities:
        ver = session.get(ActivityVersion, act.current_version_id)
        if ver is None or ver.status != VersionStatus.PUBLISHED:
            continue
        act_attempts = attempts_by_act.get(act.id, [])
        active = next((a for a in act_attempts if a.status == PracticeAttemptStatus.IN_PROGRESS), None)
        completed = [a for a in act_attempts if a.status == PracticeAttemptStatus.COMPLETED]
        latest_done = completed[0] if completed else None
        status = "IN_PROGRESS" if active else ("COMPLETED" if latest_done else "NOT_STARTED")
        act_history = []
        for done in completed:
            dur = 0
            if done.completed_at:
                dur = max(
                    1,
                    int((ensure_utc(done.completed_at) - ensure_utc(done.started_at)).total_seconds() // 60),
                )
            h_item = {
                "attemptId": str(done.id),
                "practiceId": str(act.id),
                "practiceTitle": act.title,
                "attemptNumber": done.attempt_number,
                "completedAt": ensure_utc(done.completed_at or done.last_saved_at).isoformat(),
                "score": {
                    "correct": done.correct_count,
                    "total": done.total_count,
                    "percentage": float(done.score_percentage or 0),
                },
                "durationMinutes": dur,
                "resultHref": f"/student/classes/{class_id}/practice/{act.id}/attempts/{done.id}/result",
            }
            act_history.append(h_item)
            history_all.append(h_item)

        active_ver = (
            session.get(ActivityVersion, active.activity_version_id) if active is not None else None
        )
        items.append(
            {
                "id": str(act.id),
                "classId": str(class_id),
                "title": act.title,
                "topic": act.topic,
                "questionCount": len(ver.content_snapshot_json or []),
                "status": status,
                "publishedVersionId": str(ver.id),
                "publishedVersionNumber": ver.version_number,
                "lastCompletedAt": (
                    ensure_utc(latest_done.completed_at).isoformat()
                    if latest_done and latest_done.completed_at
                    else None
                ),
                "lastScore": (
                    {
                        "correct": latest_done.correct_count,
                        "total": latest_done.total_count,
                        "percentage": float(latest_done.score_percentage or 0),
                    }
                    if latest_done
                    else None
                ),
                "activeAttemptId": str(active.id) if active else None,
                "latestResultAttemptId": str(latest_done.id) if latest_done else None,
                "currentQuestionIndex": active.current_question_index if active else 0,
                "totalAttempts": len(act_attempts),
                "history": act_history,
                "activeAttemptVersionNumber": active_ver.version_number if active_ver else None,
                "activeAttemptQuestionCount": (
                    len(active_ver.content_snapshot_json or []) if active_ver else None
                ),
            }
        )
    return {
        "classId": str(class_id),
        "activities": items,
        "completedHistoryCount": len(history_all),
        "history": history_all,
    }


def start_practice_attempt(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    student_id: UUID,
    intent: str,
) -> dict[str, Any]:
    with transaction(session):
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        if activity.current_version_id is None:
            raise AppError(404)
        version = _get_version(session, activity.current_version_id)
        if version.status != VersionStatus.PUBLISHED:
            raise AppError(404)
        existing = session.scalar(
            select(PracticeAttempt)
            .where(
                PracticeAttempt.activity_id == practice_id,
                PracticeAttempt.student_id == student_id,
                PracticeAttempt.status == PracticeAttemptStatus.IN_PROGRESS,
            )
            .order_by(desc(PracticeAttempt.attempt_number))
        )
        if existing is not None and intent in {"start", "resume"}:
            pinned_ver = _get_version(session, existing.activity_version_id)
            return {
                "attempt_id": str(existing.id),
                "published_version_id": str(pinned_ver.id),
                "published_version_number": pinned_ver.version_number,
                "href": f"/student/classes/{class_id}/practice/{practice_id}/attempts/{existing.id}",
            }
        last_no = (
            session.scalar(
                select(PracticeAttempt.attempt_number)
                .where(
                    PracticeAttempt.activity_id == practice_id,
                    PracticeAttempt.student_id == student_id,
                )
                .order_by(desc(PracticeAttempt.attempt_number))
                .limit(1)
            )
            or 0
        )
        now = utcnow()
        attempt = PracticeAttempt(
            school_id=school_id,
            class_id=class_id,
            activity_id=practice_id,
            activity_version_id=version.id,
            student_id=student_id,
            attempt_number=last_no + 1,
            status=PracticeAttemptStatus.IN_PROGRESS,
            current_question_index=0,
            started_at=now,
            last_saved_at=now,
            total_count=len(version.content_snapshot_json or []),
        )
        session.add(attempt)
        session.flush()
    return {
        "attempt_id": str(attempt.id),
        "published_version_id": str(version.id),
        "published_version_number": version.version_number,
        "href": f"/student/classes/{class_id}/practice/{practice_id}/attempts/{attempt.id}",
    }


async def get_practice_attempt_detail(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
    class_name: str,
    primary_teacher_name: str,
    document: DocumentPort,
    correlation_id: str,
) -> dict[str, Any]:
    attempt = session.scalar(
        select(PracticeAttempt).where(
            PracticeAttempt.id == attempt_id,
            PracticeAttempt.activity_id == practice_id,
            PracticeAttempt.class_id == class_id,
            PracticeAttempt.school_id == school_id,
        )
    )
    if attempt is None or attempt.student_id != student_id:
        raise AppError(404)
    activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
    version = _get_version(session, attempt.activity_version_id)
    answers = list(
        session.scalars(select(PracticeAnswer).where(PracticeAnswer.attempt_id == attempt.id))
    )
    grants = await _optional_grants(document, class_id, school_id, correlation_id)
    public_questions = []
    for raw_q in version.content_snapshot_json or []:
        pub = with_visible_blocks(
            strip_answer_keys(raw_q, audience="student"), grants, audience="student"
        )
        if pub.get("sourceRef"):
            masked = mask_current_source(pub["sourceRef"], grants)
            pub["sourceRef"] = masked
            if masked is None or not masked.get("accessible"):
                pub.pop("sourceReference", None)
        elif raw_q.get("sourceReference"):
            pub["sourceReference"] = raw_q["sourceReference"]
        public_questions.append(pub)

    saved_answers = {ans.question_id: ans.answer_json for ans in answers}
    checked_feedbacks: dict[str, Any] = {}
    for ans in answers:
        if ans.is_checked and ans.feedback_json:
            fb = dict(ans.feedback_json)
            if fb.get("sourceRef"):
                masked = mask_current_source(fb["sourceRef"], grants)
                fb["sourceRef"] = masked
                if masked is None or not masked.get("accessible"):
                    fb["sourceReference"] = None
            checked_feedbacks[ans.question_id] = fb

    return {
        "attemptId": str(attempt.id),
        "practiceId": str(practice_id),
        "classId": str(class_id),
        "ownerUserId": str(attempt.student_id),
        "publishedVersionId": str(version.id),
        "publishedVersionNumber": version.version_number,
        "className": class_name or str(class_id),
        "title": activity.title,
        "topic": activity.topic,
        "primaryTeacherName": primary_teacher_name or "Giáo viên phụ trách",
        "questions": public_questions,
        "savedAnswers": saved_answers,
        "checkedFeedbacks": checked_feedbacks,
        "lastSavedAt": ensure_utc(attempt.last_saved_at).isoformat(),
        "startedAt": ensure_utc(attempt.started_at).isoformat(),
        "currentQuestionIndex": attempt.current_question_index,
        "isCompleted": attempt.status == PracticeAttemptStatus.COMPLETED,
        "completedAt": (
            ensure_utc(attempt.completed_at).isoformat() if attempt.completed_at else None
        ),
    }


def save_practice_attempt_draft(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
    answers: dict[str, dict[str, Any]],
    current_question_index: int | None,
) -> dict[str, Any]:
    with transaction(session):
        attempt = session.scalar(
            select(PracticeAttempt)
            .where(
                PracticeAttempt.id == attempt_id,
                PracticeAttempt.activity_id == practice_id,
                PracticeAttempt.class_id == class_id,
                PracticeAttempt.school_id == school_id,
            )
            .with_for_update()
        )
        if attempt is None or attempt.student_id != student_id:
            raise AppError(404)
        if attempt.status != PracticeAttemptStatus.IN_PROGRESS:
            raise AppError(409)
        version = _get_version(session, attempt.activity_version_id)
        valid_qids = {str(q["id"]) for q in (version.content_snapshot_json or [])}
        now = utcnow()
        for qid, ans_payload in answers.items():
            if qid not in valid_qids:
                raise AppError(422)
            row = session.scalar(
                select(PracticeAnswer).where(
                    PracticeAnswer.attempt_id == attempt.id,
                    PracticeAnswer.question_id == qid,
                )
            )
            if row is None:
                session.add(
                    PracticeAnswer(
                        attempt_id=attempt.id,
                        question_id=qid,
                        answer_json=ans_payload,
                        updated_at=now,
                    )
                )
            else:
                row.answer_json = ans_payload
                row.updated_at = now
        if current_question_index is not None:
            attempt.current_question_index = current_question_index
        attempt.last_saved_at = now
    return {"saved_at": now.isoformat()}


def _raise_if_assessment_locked(session: Session, student_id: UUID, school_id: UUID) -> None:
    lock = assessment_service.active_lock_info(session, student_id, school_id)
    if lock is not None:
        title = lock.get("title") or ""
        msg = (
            f'Bạn đang làm bài kiểm tra chính thức "{title}", nên không thể kiểm tra đáp án hoặc xem gợi ý lúc này.'
            if title
            else None
        )
        raise AppError(403, "ASSESSMENT_LOCK_ACTIVE", message=msg)


def _practice_feedback_title(outcome) -> str:
    if outcome.is_self_check:
        return "Tự đối chiếu đáp án mẫu"
    if outcome.is_correct:
        return "Chính xác!"
    if outcome.score is not None and outcome.score > 0:
        return f"Đúng một phần ({outcome.score:g}/{outcome.max_score:g} điểm)"
    return "Chưa chính xác"


async def check_practice_answer(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
    question_id: str,
    answer: dict[str, Any],
    document: DocumentPort,
    correlation_id: str,
) -> dict[str, Any]:
    _raise_if_assessment_locked(session, student_id, school_id)
    with transaction(session):
        attempt = session.scalar(
            select(PracticeAttempt)
            .where(
                PracticeAttempt.id == attempt_id,
                PracticeAttempt.activity_id == practice_id,
                PracticeAttempt.class_id == class_id,
                PracticeAttempt.school_id == school_id,
            )
            .with_for_update()
        )
        if attempt is None or attempt.student_id != student_id:
            raise AppError(404)
        if attempt.status != PracticeAttemptStatus.IN_PROGRESS:
            raise AppError(409)
        version = _get_version(session, attempt.activity_version_id)
        question = next(
            (q for q in (version.content_snapshot_json or []) if str(q["id"]) == question_id),
            None,
        )
        if question is None:
            raise AppError(404)
        outcome = grade_question(
            question,
            answer,
            scoring_rules=(version.settings_json or {}).get("scoring_rules"),
            official=False,
        )
        now = utcnow()
        row = session.scalar(
            select(PracticeAnswer).where(
                PracticeAnswer.attempt_id == attempt.id,
                PracticeAnswer.question_id == question_id,
            )
        )
        existing_checks = int(row.check_count or 0) if row is not None else 0
        next_checks = existing_checks + 1
        if outcome.is_self_check:
            explanation_text = (
                outcome.correct_answer_text
                or str(question.get("explanation") or "")
                or "Hãy tự đối chiếu bài làm với kiến thức bài học."
            )
        else:
            explanation_text = str(question.get("explanation") or "") or (
                f"Đáp án đúng: {outcome.correct_answer_text}"
                if outcome.correct_answer_text
                else "Hãy đối chiếu lại nội dung bài học."
            )
        feedback: dict[str, Any] = {
            "questionId": question_id,
            "isCorrect": outcome.is_correct,
            "isSelfCheck": outcome.is_self_check,
            "score": outcome.score,
            "maxScore": outcome.max_score,
            "checkCount": next_checks,
            "feedbackTitle": _practice_feedback_title(outcome),
            "explanation": explanation_text,
            "sourceRef": question.get("sourceRef"),
            "sourceReference": question.get("sourceReference"),
        }
        if outcome.is_self_check:
            feedback["modelAnswer"] = outcome.correct_answer_text
        if row is None:
            session.add(
                PracticeAnswer(
                    attempt_id=attempt.id,
                    question_id=question_id,
                    answer_json=answer,
                    is_checked=True,
                    is_correct=outcome.is_correct,
                    score=outcome.score,
                    max_score=outcome.max_score,
                    check_count=1,
                    first_check_correct=outcome.is_correct,
                    first_check_score=outcome.score,
                    feedback_json=feedback,
                    updated_at=now,
                )
            )
        else:
            if existing_checks == 0:
                row.first_check_correct = outcome.is_correct
                row.first_check_score = outcome.score
            row.check_count = next_checks
            row.answer_json = answer
            row.is_checked = True
            row.is_correct = outcome.is_correct
            row.score = outcome.score
            row.max_score = outcome.max_score
            row.feedback_json = feedback
            row.updated_at = now
        attempt.last_saved_at = now

    grants = await _optional_grants(document, class_id, school_id, correlation_id)
    if feedback.get("sourceRef"):
        masked = mask_current_source(feedback["sourceRef"], grants)
        feedback["sourceRef"] = masked
        if masked is None or not masked.get("accessible"):
            feedback["sourceReference"] = None
    return feedback


async def explain_practice_mistake(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
    question_id: str,
    grade_level: int | None,
    ai: AiPort,
    document: DocumentPort,
    correlation_id: str,
) -> dict[str, Any]:
    _raise_if_assessment_locked(session, student_id, school_id)
    attempt = session.scalar(
        select(PracticeAttempt).where(
            PracticeAttempt.id == attempt_id,
            PracticeAttempt.activity_id == practice_id,
            PracticeAttempt.class_id == class_id,
            PracticeAttempt.school_id == school_id,
        )
    )
    if attempt is None or attempt.student_id != student_id:
        raise AppError(404)
    version = _get_version(session, attempt.activity_version_id)
    question = next(
        (q for q in (version.content_snapshot_json or []) if str(q["id"]) == question_id),
        None,
    )
    if question is None:
        raise AppError(404)
    ans = session.scalar(
        select(PracticeAnswer).where(
            PracticeAnswer.attempt_id == attempt.id,
            PracticeAnswer.question_id == question_id,
        )
    )
    if ans is None or not ans.is_checked or ans.is_correct is not False:
        raise AppError(409)
    outcome = grade_question(
        question,
        ans.answer_json,
        scoring_rules=(version.settings_json or {}).get("scoring_rules"),
        official=False,
    )
    misconception = ""
    if question.get("type") == "single_choice":
        chosen_id = str((ans.answer_json or {}).get("singleChoiceValue") or "")
        misconception = str((question.get("distractorMisconceptions") or {}).get(chosen_id) or "")
    pinned_evidence = []
    explanation = str(question.get("explanation") or "")
    question_prompt = str(question.get("prompt") or "")
    source_ref = question.get("sourceRef")
    fallback = {"explanation": explanation, "citations": [], "fallback": True}
    # Release DB connection back to pool before awaiting Document / AI HTTP calls.
    session.rollback()
    if source_ref and isinstance(source_ref, dict):
        grants = await _optional_grants(document, class_id, school_id, correlation_id)
        source = mask_current_source(source_ref, grants)
        if not source or not source["accessible"]:
            return fallback
        pinned_evidence = [source_ref]
    try:
        result = await ai.explain_mistake(
            school_id=school_id,
            class_id=class_id,
            grade_level=grade_level,
            question=question_prompt,
            student_choice=outcome.student_answer_text,
            correct_answer=outcome.correct_answer_text,
            misconception=misconception,
            approved_explanation=explanation,
            pinned_evidence=pinned_evidence,
            correlation_id=correlation_id,
        )
    except AppError as exc:
        if exc.status_code == 503:
            return fallback
        raise
    return {
        "explanation": result.explanation or explanation,
        "citations": result.evidence,
        "fallback": result.fallback,
    }


def finish_practice_attempt(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
) -> dict[str, Any]:
    with transaction(session):
        attempt = session.scalar(
            select(PracticeAttempt)
            .where(
                PracticeAttempt.id == attempt_id,
                PracticeAttempt.activity_id == practice_id,
                PracticeAttempt.class_id == class_id,
                PracticeAttempt.school_id == school_id,
            )
            .with_for_update()
        )
        if attempt is None or attempt.student_id != student_id:
            raise AppError(404)
        activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
        version = _get_version(session, attempt.activity_version_id)
        if attempt.status == PracticeAttemptStatus.COMPLETED:
            return {
                "attempt_id": str(attempt.id),
                "result_href": f"/student/classes/{class_id}/practice/{practice_id}/attempts/{attempt.id}/result",
                "completed_at": ensure_utc(attempt.completed_at or attempt.last_saved_at).isoformat(),
                "score": {
                    "correct": attempt.correct_count,
                    "total": attempt.total_count,
                    "percentage": float(attempt.score_percentage or 0),
                },
            }
        scoring_rules = (version.settings_json or {}).get("scoring_rules")
        questions = list(version.content_snapshot_json or [])
        answers_map = {
            row.question_id: row
            for row in session.scalars(
                select(PracticeAnswer).where(PracticeAnswer.attempt_id == attempt.id)
            )
        }
        correct_count = 0
        gradable_total = 0
        self_check_count = 0
        earned_points = 0.0
        max_gradable_points = 0.0
        first_check_correct_count = 0
        first_check_earned_points = 0.0
        question_outcomes: list[dict[str, Any]] = []
        now = utcnow()
        for q in questions:
            qid = str(q["id"])
            row = answers_map.get(qid)
            outcome = grade_question(
                q,
                row.answer_json if row is not None else None,
                scoring_rules=scoring_rules,
                official=False,
            )
            if outcome.is_self_check:
                self_check_count += 1
                if row is not None:
                    row.is_checked = True
                    row.is_correct = None
                    row.score = None
                    row.max_score = outcome.max_score
                continue

            gradable_total += 1
            max_gradable_points += float(outcome.max_score)
            if row is not None:
                if int(row.check_count or 0) == 0:
                    row.check_count = 1
                    row.first_check_correct = outcome.is_correct
                    row.first_check_score = outcome.score
                row.is_checked = True
                row.is_correct = outcome.is_correct
                row.score = outcome.score
                row.max_score = outcome.max_score
                earned_points += float(outcome.score or 0.0)
                if outcome.is_correct:
                    correct_count += 1
                fc_correct = bool(row.first_check_correct)
                fc_score = float(row.first_check_score or 0.0)
                if fc_correct:
                    first_check_correct_count += 1
                first_check_earned_points += fc_score
                question_outcomes.append(
                    {
                        "question_id": qid,
                        "topic": str(q.get("topic") or activity.topic or ""),
                        "type": normalize_question_type(str(q["type"])),
                        "first_check_correct": fc_correct,
                        "first_check_score": round(fc_score, 4),
                        "max_score": round(float(outcome.max_score), 4),
                        "check_count": int(row.check_count or 1),
                    }
                )
            else:
                question_outcomes.append(
                    {
                        "question_id": qid,
                        "topic": str(q.get("topic") or activity.topic or ""),
                        "type": normalize_question_type(str(q["type"])),
                        "first_check_correct": False,
                        "first_check_score": 0.0,
                        "max_score": round(float(outcome.max_score), 4),
                        "check_count": 0,
                    }
                )
        pct = round((earned_points / max_gradable_points) * 100.0, 2) if max_gradable_points > 0 else 0.0
        first_check_pct = (
            round((first_check_earned_points / max_gradable_points) * 100.0, 2)
            if max_gradable_points > 0
            else 0.0
        )
        attempt.status = PracticeAttemptStatus.COMPLETED
        attempt.completed_at = now
        attempt.last_saved_at = now
        attempt.correct_count = correct_count
        attempt.total_count = gradable_total
        attempt.score_percentage = pct
        # Rule D8: Practice emits its own evidence event and NEVER writes to learning.grades.
        record_outbox_event(
            session,
            event_type="practice.attempt.completed",
            aggregate_type="practice_attempt",
            aggregate_id=attempt.id,
            aggregate_version=1,
            payload_json={
                "school_id": str(school_id),
                "class_id": str(class_id),
                "student_id": str(student_id),
                "activity_id": str(activity.id),
                "activity_version_id": str(version.id),
                "attempt_id": str(attempt.id),
                "topic": activity.topic,
                "correct_count": correct_count,
                "total_count": gradable_total,
                "gradable_count": gradable_total,
                "self_check_count": self_check_count,
                "score_percentage": pct,
                "first_check_correct_count": first_check_correct_count,
                "first_check_score_percentage": first_check_pct,
                "question_outcomes": question_outcomes,
                "completed_at": now.isoformat(),
            },
        )
    return {
        "attempt_id": str(attempt.id),
        "result_href": f"/student/classes/{class_id}/practice/{practice_id}/attempts/{attempt.id}/result",
        "completed_at": now.isoformat(),
        "score": {"correct": correct_count, "total": gradable_total, "percentage": pct},
    }


async def get_practice_result_detail(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    practice_id: UUID,
    attempt_id: UUID,
    student_id: UUID,
    class_name: str,
    document: DocumentPort,
    correlation_id: str,
) -> dict[str, Any]:
    attempt = session.scalar(
        select(PracticeAttempt).where(
            PracticeAttempt.id == attempt_id,
            PracticeAttempt.activity_id == practice_id,
            PracticeAttempt.class_id == class_id,
            PracticeAttempt.school_id == school_id,
        )
    )
    if attempt is None or attempt.student_id != student_id:
        raise AppError(404)
    if attempt.status != PracticeAttemptStatus.COMPLETED:
        raise AppError(409)
    activity = _get_activity(session, school_id, class_id, practice_id, ActivityKind.PRACTICE)
    version = _get_version(session, attempt.activity_version_id)
    answers_map = {
        row.question_id: row
        for row in session.scalars(
            select(PracticeAnswer).where(PracticeAnswer.attempt_id == attempt.id)
        )
    }
    grants = await _optional_grants(document, class_id, school_id, correlation_id)
    scoring_rules = (version.settings_json or {}).get("scoring_rules")
    result_items = []
    correct_cnt = incorrect_cnt = unanswered_cnt = self_check_cnt = gradable_total = 0
    earned_points = max_gradable_points = 0.0
    for idx, q in enumerate(version.content_snapshot_json or [], 1):
        qid = str(q["id"])
        row = answers_map.get(qid)
        outcome = grade_question(
            q,
            row.answer_json if row else None,
            scoring_rules=scoring_rules,
            official=False,
        )
        if outcome.is_self_check:
            self_check_cnt += 1
            if row is None or not outcome.student_answer_text:
                unanswered_cnt += 1
        else:
            gradable_total += 1
            max_gradable_points += float(outcome.max_score)
            earned_points += float(outcome.score or 0.0)
            if row is None or not outcome.student_answer_text:
                unanswered_cnt += 1
            elif outcome.is_correct:
                correct_cnt += 1
            else:
                incorrect_cnt += 1
        sref = mask_current_source(q.get("sourceRef"), grants)
        source_reference = (
            q.get("sourceReference")
            if (not q.get("sourceRef") or (sref and sref.get("accessible")))
            else None
        )
        explanation_text = (
            (outcome.correct_answer_text or str(q.get("explanation") or ""))
            if outcome.is_self_check
            else str(q.get("explanation") or "")
        )
        item_view: dict[str, Any] = {
            "id": qid,
            "questionNumber": idx,
            "prompt": str(q.get("prompt") or ""),
            "type": normalize_question_type(str(q["type"])),
            "studentAnswerText": outcome.student_answer_text,
            "correctAnswerText": outcome.correct_answer_text,
            "isCorrect": outcome.is_correct,
            "isSelfCheck": outcome.is_self_check,
            "score": outcome.score,
            "maxScore": outcome.max_score,
            "explanation": explanation_text,
            "sourceReference": source_reference,
            "sourceRef": sref,
        }
        if outcome.is_self_check:
            item_view["modelAnswer"] = outcome.correct_answer_text
        result_items.append(item_view)
    completed_at = ensure_utc(attempt.completed_at or attempt.last_saved_at)
    started_at = ensure_utc(attempt.started_at)
    duration_min = max(1, int((completed_at - started_at).total_seconds() // 60))
    pct = round((earned_points / max_gradable_points) * 100.0, 2) if max_gradable_points > 0 else 0.0
    return {
        "attemptId": str(attempt.id),
        "practiceId": str(practice_id),
        "classId": str(class_id),
        "ownerUserId": str(attempt.student_id),
        "publishedVersionId": str(version.id),
        "publishedVersionNumber": version.version_number,
        "className": class_name or str(class_id),
        "title": activity.title,
        "attemptNumber": attempt.attempt_number,
        "completedAt": completed_at.astimezone(UTC).isoformat(),
        "startedAt": started_at.astimezone(UTC).isoformat(),
        "durationMinutes": duration_min,
        "score": {
            "correct": correct_cnt,
            "total": gradable_total,
            "percentage": pct,
            "earnedPoints": round(earned_points, 2),
            "maxPoints": round(max_gradable_points, 2),
        },
        "gradableCount": gradable_total,
        "selfCheckCount": self_check_cnt,
        "correctCount": correct_cnt,
        "incorrectCount": incorrect_cnt,
        "unansweredCount": unanswered_cnt,
        "questions": result_items,
    }
