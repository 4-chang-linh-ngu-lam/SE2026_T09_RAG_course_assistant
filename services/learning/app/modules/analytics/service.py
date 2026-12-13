from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.db import ensure_utc, utcnow
from app.common.errors import AppError
from app.modules.assessment.models import AssessmentAttempt, AssessmentAttemptStatus
from app.modules.assignment.models import AssignmentSubmission
from app.modules.bank.models import Activity, ActivityVersion
from app.modules.grading.models import Grade, GradeRevision, GradeRevisionStatus, GradeTargetType
from app.modules.practice.models import PracticeAnswer, PracticeAttempt, PracticeAttemptStatus

MAX_EVIDENCE = 500
RECOMMENDATION_WINDOW_DAYS = 30
MIN_DISTINCT_QUESTIONS = 3


def _in_window(value: datetime | None, start: datetime, end: datetime) -> datetime | None:
    if value is None:
        return None
    timestamp = ensure_utc(value)
    return timestamp if start <= timestamp <= end else None


def _topic(activity: Activity, version: ActivityVersion) -> str:
    activity_topic = (activity.topic or "").strip()
    if activity_topic:
        return activity_topic
    topics = {
        str(question.get("topic")).strip()
        for question in (version.content_snapshot_json or [])
        if isinstance(question, dict) and isinstance(question.get("topic"), str) and question["topic"].strip()
    }
    return next(iter(topics)) if len(topics) == 1 else ""


def _grade_rows(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    student_ids: set[UUID] | None,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Grade, GradeRevision, Activity)
        .join(GradeRevision, GradeRevision.id == Grade.effective_revision_id)
        .join(Activity, Activity.id == Grade.activity_id)
        .where(
            Grade.school_id == school_id,
            Grade.class_id == class_id,
            Grade.is_released.is_(True),
            GradeRevision.status == GradeRevisionStatus.APPROVED,
            Activity.school_id == school_id,
        )
        .order_by(Grade.updated_at.desc(), Grade.id.desc())
    ).all()
    evidence: list[dict[str, Any]] = []
    for grade, revision, activity in rows:
        if student_ids is not None and grade.student_id not in student_ids:
            continue
        if revision.max_score <= 0:
            continue
        if grade.target_type == GradeTargetType.ASSIGNMENT_SUBMISSION:
            target = session.get(AssignmentSubmission, grade.target_id)
            kind = "ASSIGNMENT"
            occurred_at = _in_window(target.submitted_at if target else None, start, end)
            attempt_id = None
            version_id = target.activity_version_id if target else None
        elif grade.target_type == GradeTargetType.ASSESSMENT_ATTEMPT:
            target = session.get(AssessmentAttempt, grade.target_id)
            kind = "ASSESSMENT"
            occurred_at = _in_window(target.submitted_at if target else None, start, end)
            if target is None or target.status != AssessmentAttemptStatus.RELEASED:
                continue
            attempt_id = target.id
            version_id = target.activity_version_id
        else:
            continue
        if occurred_at is None or version_id is None:
            continue
        try:
            score = Decimal(revision.total_score) * Decimal(10) / Decimal(revision.max_score)
        except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
            continue
        if not score.is_finite() or score < 0 or score > 10:
            continue
        version = session.get(ActivityVersion, version_id)
        evidence.append(
            {
                "id": str(grade.target_id),
                "attempt_id": str(attempt_id) if attempt_id else None,
                "assignment_id": str(activity.id) if kind == "ASSIGNMENT" else None,
                "kind": kind,
                "class_id": str(class_id),
                "student_id": str(grade.student_id),
                "resource_id": str(activity.id),
                "title": activity.title,
                "topic": _topic(activity, version) if version else (activity.topic or ""),
                "occurred_at": occurred_at.isoformat(),
                "grade_version": int(grade.effective_version),
                "score": float(score.quantize(Decimal("0.01"))),
                "max_score": 10.0,
            }
        )
    return evidence


def _practice_rows(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    student_ids: set[UUID] | None,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    attempts = session.scalars(
        select(PracticeAttempt)
        .where(
            PracticeAttempt.school_id == school_id,
            PracticeAttempt.class_id == class_id,
            PracticeAttempt.status == PracticeAttemptStatus.COMPLETED,
            PracticeAttempt.completed_at.is_not(None),
            PracticeAttempt.score_percentage.is_not(None),
        )
        .order_by(PracticeAttempt.completed_at.desc(), PracticeAttempt.id.desc())
    )
    evidence: list[dict[str, Any]] = []
    for attempt in attempts:
        if student_ids is not None and attempt.student_id not in student_ids:
            continue
        occurred_at = _in_window(attempt.completed_at, start, end)
        activity = session.get(Activity, attempt.activity_id)
        version = session.get(ActivityVersion, attempt.activity_version_id)
        if occurred_at is None or activity is None or version is None:
            continue
        score_percent = Decimal(attempt.score_percentage)
        if not score_percent.is_finite() or score_percent < 0 or score_percent > 100:
            continue
        evidence.append(
            {
                "id": str(attempt.id),
                "attempt_id": str(attempt.id),
                "assignment_id": None,
                "kind": "PRACTICE",
                "class_id": str(class_id),
                "student_id": str(attempt.student_id),
                "resource_id": str(activity.id),
                "title": activity.title,
                "topic": _topic(activity, version),
                "occurred_at": occurred_at.isoformat(),
                "grade_version": int(version.version_number),
                "score": float((score_percent / Decimal(10)).quantize(Decimal("0.01"))),
                "max_score": 10.0,
            }
        )
    return evidence


def _evidence(
    session: Session,
    school_id: UUID,
    class_id: UUID,
    student_ids: set[UUID] | None,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    rows = _grade_rows(session, school_id, class_id, student_ids, start, end)
    rows.extend(_practice_rows(session, school_id, class_id, student_ids, start, end))
    rows.sort(key=lambda row: (row["occurred_at"], row["id"]), reverse=True)
    return rows


def _topic_evidence(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        topic = row["topic"]
        if not topic:
            continue
        data = grouped.setdefault(topic, {"count": 0, "resources": set()})
        data["count"] += 1
        data["resources"].add(row["resource_id"])
    return [
        {
            "topic": topic,
            "count": grouped[topic]["count"],
            "independent_resource_count": len(grouped[topic]["resources"]),
            "conclusion": "INSUFFICIENT_DATA",
        }
        for topic in sorted(grouped)
    ]


def _window(from_at: datetime | None, as_of: datetime | None) -> tuple[datetime, datetime]:
    if (from_at is not None and from_at.utcoffset() is None) or (
        as_of is not None and as_of.utcoffset() is None
    ):
        raise AppError(422, "ANALYTICS_TIME_RANGE_INVALID")
    end = ensure_utc(as_of) if as_of is not None else utcnow()
    start = ensure_utc(from_at) if from_at is not None else end - timedelta(days=RECOMMENDATION_WINDOW_DAYS)
    if start > end:
        raise AppError(422, "ANALYTICS_TIME_RANGE_INVALID")
    return start, end


def student_analytics(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    student_id: UUID,
    from_at: datetime | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    start, end = _window(from_at, as_of)
    rows = _evidence(session, school_id, class_id, {student_id}, start, end)
    return {
        "classroom_id": str(class_id),
        "user_id": str(student_id),
        "server_now": utcnow().isoformat(),
        "from_at": start.isoformat(),
        "as_of": end.isoformat(),
        "evidence": rows[:MAX_EVIDENCE],
        "topics": _topic_evidence(rows),
        "truncated": len(rows) > MAX_EVIDENCE,
    }


def class_analytics(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    members: list[Any],
    from_at: datetime | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    start, end = _window(from_at, as_of)
    member_ids = {member.student_id for member in members}
    rows = _evidence(session, school_id, class_id, member_ids, start, end)
    official = [row for row in rows if row["kind"] != "PRACTICE"]
    aggregates: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        aggregates[(row["kind"], row["resource_id"])].append(row)
    activities = []
    for (kind, resource_id), activity_rows in sorted(aggregates.items()):
        scores = [Decimal(str(row["score"])) for row in activity_rows]
        activities.append(
            {
                "resource_id": resource_id,
                "kind": kind,
                "title": activity_rows[0]["title"],
                "count": len(activity_rows),
                "distinct_students": len({row["student_id"] for row in activity_rows}),
                "mean_score": str(sum(scores, Decimal(0)) / len(scores)) if scores else None,
                "maximum": 10,
                "distribution": [
                    {"label": label, "count": sum(lower <= float(row["score"]) < upper for row in activity_rows)}
                    for label, lower, upper in (
                        ("0–<4", 0, 4),
                        ("4–<6", 4, 6),
                        ("6–<8", 6, 8),
                        ("8–10", 8, 10.000001),
                    )
                ],
            }
        )
    student_rows = []
    for member in members:
        user_rows = [row for row in rows if row["student_id"] == str(member.student_id)]
        student_rows.append(
            {
                "id": str(member.student_id),
                "name": member.student_display_name or "Học sinh",
                "official_results": sum(row["kind"] != "PRACTICE" for row in user_rows),
                "practice_attempts": sum(row["kind"] == "PRACTICE" for row in user_rows),
            }
        )
    return {
        "classroom_id": str(class_id),
        "from_at": start.isoformat(),
        "as_of": end.isoformat(),
        "attempts": len(rows),
        "published_attempts": len(official),
        "average_score_10": (
            str(sum((Decimal(str(row["score"])) for row in official), Decimal(0)) / len(official))
            if official
            else None
        ),
        "evidence_status": "AVAILABLE" if official else "INSUFFICIENT_DATA",
        "completion": None,
        "completion_evidence": "ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE",
        "activities": activities,
        "students": student_rows,
        "topics": _topic_evidence(rows),
        "tutor": {
            "available": False,
            "minimum_participants": 5,
            "total_participants": None,
            "topics": [],
            "message": "Không có dữ liệu Tutor đã được tổng hợp trong phạm vi hiện tại.",
        },
        "truncated": len(rows) > MAX_EVIDENCE,
    }


def school_analytics(session: Session, *, school_id: UUID, class_ids: list[UUID]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for class_id in class_ids:
        rows.extend(_evidence(session, school_id, class_id, None, datetime.min.replace(tzinfo=UTC), utcnow()))
    official = [row for row in rows if row["kind"] != "PRACTICE"]
    return {
        "as_of": utcnow().isoformat(),
        "class_count": len(class_ids),
        "attempts": len(rows),
        "published_attempts": len(official),
        "average_score_10": (
            str(sum((Decimal(str(row["score"])) for row in official), Decimal(0)) / len(official))
            if official
            else None
        ),
        "evidence_status": "AVAILABLE" if official else "INSUFFICIENT_DATA",
    }


def recommendations(
    session: Session,
    *,
    school_id: UUID,
    class_id: UUID,
    student_id: UUID,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    if as_of is not None and as_of.utcoffset() is None:
        raise AppError(422, "ANALYTICS_TIME_RANGE_INVALID")
    end = ensure_utc(as_of) if as_of is not None else utcnow()
    start = end - timedelta(days=RECOMMENDATION_WINDOW_DAYS)
    samples: dict[tuple[str, str, str], tuple[datetime, str, Decimal, Decimal]] = {}

    def keep(source: str, topic: str, question_id: str, occurred: datetime, attempt_id: UUID, score: Decimal, maximum: Decimal):
        key = source, topic, question_id
        prior = samples.get(key)
        candidate = (occurred, str(attempt_id), score, maximum)
        if prior is None or (candidate[0], candidate[1]) > (prior[0], prior[1]):
            samples[key] = candidate

    practices = session.scalars(
        select(PracticeAttempt).where(
            PracticeAttempt.school_id == school_id,
            PracticeAttempt.class_id == class_id,
            PracticeAttempt.student_id == student_id,
            PracticeAttempt.status == PracticeAttemptStatus.COMPLETED,
            PracticeAttempt.completed_at >= start,
            PracticeAttempt.completed_at <= end,
        )
    )
    for attempt in practices:
        activity = session.get(Activity, attempt.activity_id)
        version = session.get(ActivityVersion, attempt.activity_version_id)
        if activity is None or version is None:
            continue
        questions = {str(q.get("id")): q for q in (version.content_snapshot_json or []) if isinstance(q, dict)}
        answers = session.scalars(
            select(PracticeAnswer).where(
                PracticeAnswer.attempt_id == attempt.id,
                PracticeAnswer.is_checked.is_(True),
                PracticeAnswer.is_correct.is_not(None),
            )
        )
        completed_at = ensure_utc(attempt.completed_at)
        for answer in answers:
            q = questions.get(answer.question_id)
            if q is None:
                continue
            topic = str(q.get("topic") or activity.topic or "").strip()
            if not topic:
                continue
            maximum = Decimal(str(q.get("points", 1)))
            keep("PRACTICE", topic, answer.question_id, completed_at, attempt.id, maximum if answer.is_correct else Decimal(0), maximum)

    grades = session.execute(
        select(Grade, GradeRevision, AssessmentAttempt, Activity, ActivityVersion)
        .join(GradeRevision, GradeRevision.id == Grade.effective_revision_id)
        .join(AssessmentAttempt, AssessmentAttempt.id == Grade.target_id)
        .join(Activity, Activity.id == Grade.activity_id)
        .join(ActivityVersion, ActivityVersion.id == AssessmentAttempt.activity_version_id)
        .where(
            Grade.school_id == school_id,
            Grade.class_id == class_id,
            Grade.student_id == student_id,
            Grade.target_type == GradeTargetType.ASSESSMENT_ATTEMPT,
            Grade.is_released.is_(True),
            GradeRevision.status == GradeRevisionStatus.APPROVED,
            AssessmentAttempt.status == AssessmentAttemptStatus.RELEASED,
            AssessmentAttempt.submitted_at >= start,
            AssessmentAttempt.submitted_at <= end,
        )
    ).all()
    for _grade, revision, attempt, activity, version in grades:
        scores = revision.scores_by_question_json
        if not isinstance(scores, dict):
            continue
        questions = {str(q.get("id")): q for q in (version.content_snapshot_json or []) if isinstance(q, dict)}
        occurred = ensure_utc(attempt.submitted_at)
        for question_id, score_value in scores.items():
            q = questions.get(str(question_id))
            if q is None:
                continue
            topic = str(q.get("topic") or activity.topic or "").strip()
            if not topic:
                continue
            maximum = Decimal(str(q.get("points", 1)))
            try:
                score = Decimal(str(score_value))
            except InvalidOperation:
                continue
            if maximum <= 0 or score < 0 or score > maximum:
                continue
            keep("OFFICIAL", topic, str(question_id), occurred, attempt.id, score, maximum)

    grouped: dict[tuple[str, str], list[tuple[Decimal, Decimal]]] = defaultdict(list)
    for (source_type, topic, _question_id), (_occurred, _attempt_id, score, maximum) in samples.items():
        grouped[(source_type, topic)].append((score, maximum))
    items = []
    for (source_type, topic), values in sorted(grouped.items()):
        count = len(values)
        if count < MIN_DISTINCT_QUESTIONS:
            items.append({"topic": topic, "source_type": source_type, "distinct_question_count": count, "evidence_status": "INSUFFICIENT_DATA", "score_percent": None, "action": None})
            continue
        total = sum((score for score, _ in values), Decimal(0))
        possible = sum((maximum for _, maximum in values), Decimal(0))
        percent = (total * Decimal(100) / possible).quantize(Decimal("0.01"))
        action = "REVIEW" if percent < 60 else "REINFORCE" if percent <= 80 else "ADVANCED"
        items.append({"topic": topic, "source_type": source_type, "distinct_question_count": count, "evidence_status": "AVAILABLE", "score_percent": str(percent), "action": action})
    evidence_status = "AVAILABLE" if any(item["evidence_status"] == "AVAILABLE" for item in items) else "INSUFFICIENT_DATA"
    return {"as_of": end.isoformat(), "window_start": start.isoformat(), "window_days": RECOMMENDATION_WINDOW_DAYS, "evidence_status": evidence_status, "items": items}
