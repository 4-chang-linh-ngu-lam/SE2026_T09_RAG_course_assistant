"""Public Learning API. All identities and class permissions are verified by Core."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from secrets import SystemRandom
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from learning_service.auth import authorize, require_user
from learning_service.core_clients import CoreClientError, CorePrincipal
from learning_service.db import get_db, transaction
from learning_service.internal_auth import require_service_jwt
from learning_service.models import (
    AIJob,
    Assessment,
    AssessmentItem,
    AssessmentVersion,
    Assignment,
    Attempt,
    AttemptAnswer,
    Grade,
    GradeHistory,
    OutboxEvent,
    Question,
    QuestionVersion,
)

router = APIRouter(prefix="/api/v1")
internal_router = APIRouter()
User = Depends(require_user)
DB = Depends(get_db)
AI_SERVICE = Depends(
    require_service_jwt(scopes={"learning:assessment-policy:check"}, callers={"ai"})
)


class QuestionInput(BaseModel):
    type: str = Field(pattern="^(SINGLE_CHOICE|MULTIPLE_CHOICE|TRUE_FALSE|SHORT_ESSAY)$")
    content: dict[str, Any]
    answer_key: dict[str, Any] | None = None
    rubric: dict[str, Any] | None = None
    source_refs: list[dict[str, Any]] = Field(default_factory=list)
    max_score: Decimal = Field(gt=0, le=Decimal(1000))

    @model_validator(mode="after")
    def validate_answer(self):
        if self.type == "SHORT_ESSAY":
            if self.answer_key is not None or self.rubric is None:
                raise ValueError("SHORT_ESSAY requires rubric and cannot expose an answer key")
        elif self.answer_key is None:
            raise ValueError("Objective questions require an answer key")
        return self


class AssessmentInput(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    type: str = Field(default="ASSESSMENT", pattern="^(ASSESSMENT|ASSIGNMENT|PRACTICE)$")
    policy: dict[str, Any] = Field(default_factory=dict)
    item_ids: list[UUID] = Field(min_length=1)


class AssignmentInput(BaseModel):
    opens_at: datetime | None = None
    due_at: datetime | None = None
    time_limit_seconds: int | None = Field(default=None, gt=0, le=86400)
    max_attempts: int = Field(default=1, gt=0, le=100)
    allow_late_submission: bool = False

    @model_validator(mode="after")
    def validate_schedule(self):
        for timestamp in (self.opens_at, self.due_at):
            if timestamp is not None and timestamp.utcoffset() is None:
                raise ValueError("Assignment timestamps must include a timezone")
        if self.opens_at and self.due_at and self.due_at <= self.opens_at:
            raise ValueError("Assignment deadline must follow its opening time")
        return self


class AnswerInput(BaseModel):
    answer: dict[str, Any]
    revision: int = Field(ge=0)


class GradeInput(BaseModel):
    grades: dict[UUID, Decimal]
    reason: str | None = Field(default=None, max_length=2000)


class QuestionGenerationInput(BaseModel):
    question_count: int = Field(ge=1, le=50)
    question_types: list[str] = Field(min_length=1)
    difficulty: str = Field(min_length=1, max_length=40)
    topic: str = Field(min_length=1, max_length=200)
    document_version_ids: list[UUID] = Field(default_factory=list)


class AiGradingInput(BaseModel):
    rubric: dict[str, Any]


def fail(status: int, code: str):
    raise HTTPException(status, code)


def _enqueue_ai(session: Session, job_type: str, key: str, payload: dict[str, Any]):
    existing = session.scalar(select(AIJob).where(AIJob.idempotency_key == key))
    if existing:
        if existing.type != job_type or existing.request_payload != payload:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return existing, False
    job = AIJob(
        type=job_type,
        status="PENDING",
        idempotency_key=key,
        request_payload=payload,
        next_action_at=datetime.now(UTC),
    )
    session.add(job)
    session.flush()
    return job, True


def _require_testing_mock(request: Request):
    configuration = request.app.state.configuration
    if configuration.ai_mode != "mock" or configuration.environment != "testing":
        fail(503, "AI_UNAVAILABLE")


@router.post("/classrooms/{classroom_id}/question-generation-jobs", status_code=202)
async def create_question_generation_job(
    classroom_id: UUID,
    body: QuestionGenerationInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    _require_testing_mock(request)
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    if not idempotency_key or len(idempotency_key) > 200:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    if body.document_version_ids:
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    if not set(body.question_types).issubset(
        {"SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "SHORT_ESSAY"}
    ):
        fail(422, "QUESTION_TYPE_INVALID")
    payload = {
        **body.model_dump(mode="json"),
        "classroom_id": str(classroom_id),
        "requested_by": str(user.sub),
    }
    with transaction(session):
        job, _ = _enqueue_ai(session, "QUESTION_GENERATION", idempotency_key, payload)
    return {"id": str(job.id), "status": job.status}


@router.post("/attempts/{attempt_id}/ai-grading-jobs", status_code=202)
async def create_ai_grading_job(
    attempt_id: UUID,
    body: AiGradingInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    _require_testing_mock(request)
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    if not idempotency_key or len(idempotency_key) > 200:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    essay = [
        i.id
        for i, _, q in _item_rows(session, attempt.assessment_version_id)
        if q.type == "SHORT_ESSAY"
    ]
    answers = {
        str(a.assessment_item_id): a.answer
        for a in session.scalars(
            select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
        )
    }
    payload = {
        "attempt_id": str(attempt.id),
        "classroom_id": str(assessment.classroom_id),
        "requested_by": str(user.sub),
        "rubric": body.rubric,
        "essay_item_ids": [str(i) for i in essay],
        "answers": answers,
    }
    with transaction(session):
        job, _ = _enqueue_ai(session, "ESSAY_GRADING", idempotency_key, payload)
    return {"id": str(job.id), "status": job.status}


@router.get("/ai-jobs/{job_id}")
async def get_ai_job(
    job_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    job = session.get(AIJob, job_id)
    if job is None:
        fail(404, "NOT_FOUND")
    classroom_id = UUID(job.request_payload["classroom_id"])
    action = "ASSESSMENT_MANAGE" if job.type == "QUESTION_GENERATION" else "GRADE_MANAGE"
    await authorize(request, user, session, classroom_id, action)
    if job.request_payload.get("requested_by") != str(user.sub):
        fail(403, "FORBIDDEN")
    return {
        "id": str(job.id),
        "type": job.type,
        "status": job.status,
        "result": job.result_payload,
        "error_code": job.error_code,
    }


@router.post("/question-generation-jobs/{job_id}/approve", status_code=201)
async def approve_generated_questions(
    job_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    job = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
    if job is None or job.type != "QUESTION_GENERATION":
        fail(404, "NOT_FOUND")
    classroom_id = UUID(job.request_payload["classroom_id"])
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    job = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
    if job is None:
        fail(404, "NOT_FOUND")
    if job.request_payload.get("requested_by") != str(user.sub):
        fail(403, "FORBIDDEN")
    if job.status != "SUCCEEDED" or not job.result_payload:
        fail(409, "AI_JOB_NOT_READY")
    if job.result_payload.get("approved_question_ids"):
        return {
            "question_ids": job.result_payload["approved_question_ids"],
            "reviewed_by": str(user.sub),
        }
    proposed = job.result_payload.get("questions")
    if not isinstance(proposed, list) or not proposed:
        fail(422, "AI_RESULT_INVALID")
    validated = []
    try:
        for raw in proposed:
            item = QuestionInput.model_validate({**raw, "max_score": raw.get("max_score", "1")})
            if item.source_refs:
                fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
            validated.append(item)
    except (ValueError, TypeError):
        fail(422, "AI_RESULT_INVALID")
    created = []
    with transaction(session):
        for item in validated:
            question = Question(
                classroom_id=classroom_id, author_id=user.sub, type=item.type, status="ACTIVE"
            )
            session.add(question)
            session.flush()
            version = QuestionVersion(
                question_id=question.id,
                version_number=1,
                content=item.content,
                answer_key=item.answer_key,
                rubric=item.rubric,
                source_refs=item.source_refs,
                max_score=item.max_score,
            )
            session.add(version)
            session.flush()
            question.current_version_id = version.id
            created.append(str(question.id))
        result_payload = dict(job.result_payload)
        result_payload["approved_question_ids"] = created
        result_payload["reviewed_by"] = str(user.sub)
        job.result_payload = result_payload
    return {"question_ids": created, "reviewed_by": str(user.sub)}


def question_data(q: Question, v: QuestionVersion, *, reveal: bool) -> dict[str, Any]:
    result = {
        "id": str(q.id),
        "classroom_id": str(q.classroom_id),
        "type": q.type,
        "status": q.status,
        "version_id": str(v.id),
        "version": v.version_number,
        "content": v.content,
        "max_score": str(v.max_score),
    }
    if reveal:
        result.update(answer_key=v.answer_key, rubric=v.rubric)
    return result


def _public_content(value: Any) -> Any:
    hidden = {"answer", "answer_key", "correct", "is_correct", "explanation", "rubric", "solution"}
    if isinstance(value, dict):
        return {
            key: _public_content(item) for key, item in value.items() if key.lower() not in hidden
        }
    if isinstance(value, list):
        return [_public_content(item) for item in value]
    return value


@router.post("/classrooms/{classroom_id}/questions", status_code=201)
async def create_question(
    classroom_id: UUID,
    body: QuestionInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    if body.source_refs:
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    with transaction(session):
        q = Question(classroom_id=classroom_id, author_id=user.sub, type=body.type, status="ACTIVE")
        session.add(q)
        session.flush()
        v = QuestionVersion(
            question_id=q.id,
            version_number=1,
            content=body.content,
            answer_key=body.answer_key,
            rubric=body.rubric,
            source_refs=body.source_refs,
            max_score=body.max_score,
        )
        session.add(v)
        session.flush()
        q.current_version_id = v.id
    return question_data(q, v, reveal=True)


@router.get("/classrooms/{classroom_id}/questions")
async def list_questions(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    rows = session.execute(
        select(Question, QuestionVersion)
        .join(QuestionVersion, QuestionVersion.id == Question.current_version_id)
        .where(Question.classroom_id == classroom_id, Question.status != "ARCHIVED")
        .order_by(Question.created_at.desc())
    ).all()
    return {"items": [question_data(q, v, reveal=True) for q, v in rows]}


@router.post("/questions/{question_id}/versions", status_code=201)
async def create_question_version(
    question_id: UUID,
    body: QuestionInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    q = session.scalar(select(Question).where(Question.id == question_id).with_for_update())
    if q is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, q.classroom_id, "ASSESSMENT_MANAGE")
    q = session.scalar(select(Question).where(Question.id == question_id).with_for_update())
    if q is None:
        fail(404, "NOT_FOUND")
    if q.type != body.type:
        fail(422, "QUESTION_TYPE_IMMUTABLE")
    if body.source_refs:
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    latest = session.scalar(
        select(QuestionVersion)
        .where(QuestionVersion.question_id == q.id)
        .order_by(QuestionVersion.version_number.desc())
        .limit(1)
    )
    with transaction(session):
        v = QuestionVersion(
            question_id=q.id,
            version_number=(latest.version_number + 1 if latest else 1),
            content=body.content,
            answer_key=body.answer_key,
            rubric=body.rubric,
            source_refs=body.source_refs,
            max_score=body.max_score,
        )
        session.add(v)
        session.flush()
        q.current_version_id = v.id
    return question_data(q, v, reveal=True)


@router.get("/questions/{question_id}")
async def get_question(
    question_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    q = session.get(Question, question_id)
    if q is None or q.status == "ARCHIVED":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, q.classroom_id, "ASSESSMENT_MANAGE")
    version = session.get(QuestionVersion, q.current_version_id)
    if version is None:
        fail(404, "NOT_FOUND")
    return question_data(q, version, reveal=True)


@router.delete("/questions/{question_id}", status_code=204)
async def archive_question(
    question_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    q = session.get(Question, question_id)
    if q is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, q.classroom_id, "ASSESSMENT_MANAGE")
    with transaction(session):
        q.status = "ARCHIVED"
    return Response(status_code=204)


@router.post("/questions/{question_id}/approve")
async def approve_question(
    question_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    q = session.get(Question, question_id)
    if q is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, q.classroom_id, "ASSESSMENT_MANAGE")
    with transaction(session):
        q.status = "ACTIVE"
    return {"id": str(q.id), "status": q.status}


@router.post("/classrooms/{classroom_id}/assessments", status_code=201)
async def create_assessment(
    classroom_id: UUID,
    body: AssessmentInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    if body.type == "ASSESSMENT" and body.policy.get("attempt_scoring") not in {
        "BEST",
        "LATEST",
        "AVERAGE",
    }:
        fail(422, "ATTEMPT_SCORING_POLICY_REQUIRED")
    questions = session.scalars(
        select(Question).where(
            Question.id.in_(body.item_ids),
            Question.classroom_id == classroom_id,
            Question.status == "ACTIVE",
        )
    ).all()
    if len(set(body.item_ids)) != len(body.item_ids):
        fail(422, "DUPLICATE_QUESTION")
    if len(questions) != len(set(body.item_ids)):
        fail(422, "INVALID_QUESTION")
    with transaction(session):
        assessment = Assessment(
            classroom_id=classroom_id,
            creator_id=user.sub,
            type=body.type,
            title=body.title,
            status="DRAFT",
        )
        session.add(assessment)
        session.flush()
        version = AssessmentVersion(
            assessment_id=assessment.id, version_number=1, policy=body.policy
        )
        session.add(version)
        session.flush()
        for position, question in enumerate(questions):
            qv = session.get(QuestionVersion, question.current_version_id)
            if qv is None:
                fail(422, "QUESTION_VERSION_MISSING")
            session.add(
                AssessmentItem(
                    assessment_version_id=version.id,
                    question_version_id=qv.id,
                    position=position,
                    max_score=qv.max_score,
                )
            )
        assessment.current_version_id = version.id
    return {"id": str(assessment.id), "version_id": str(version.id), "status": assessment.status}


@router.post("/assessments/{assessment_id}/publish")
async def publish_assessment(
    assessment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assessment = session.scalar(
        select(Assessment).where(Assessment.id == assessment_id).with_for_update()
    )
    if assessment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    if assessment.type == "ASSESSMENT":
        await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_APPROVE")
    assessment = session.scalar(
        select(Assessment).where(Assessment.id == assessment_id).with_for_update()
    )
    if assessment is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, assessment.current_version_id)
    if version is None or not session.scalar(
        select(AssessmentItem.id).where(AssessmentItem.assessment_version_id == version.id).limit(1)
    ):
        fail(422, "ASSESSMENT_EMPTY")
    if assessment.status == "PUBLISHED":
        return {"id": str(assessment.id), "status": assessment.status}
    with transaction(session):
        now = datetime.now(UTC)
        version.published_at = now
        version.approved_by = user.sub
        assessment.status = "PUBLISHED"
    return {"id": str(assessment.id), "status": assessment.status}


@router.post("/classrooms/{classroom_id}/assignments", status_code=201)
async def create_assignment(
    classroom_id: UUID,
    body: AssignmentInput,
    request: Request,
    assessment_id: UUID,
    user: CorePrincipal = User,
    session: Session = DB,
):
    await authorize(request, user, session, classroom_id, "ASSIGNMENT_CREATE")
    assessment = session.get(Assessment, assessment_id)
    if (
        assessment is None
        or assessment.classroom_id != classroom_id
        or assessment.status != "PUBLISHED"
    ):
        fail(404, "PUBLISHED_ASSESSMENT_NOT_FOUND")
    with transaction(session):
        assignment = Assignment(
            assessment_version_id=assessment.current_version_id,
            classroom_id=classroom_id,
            opens_at=body.opens_at,
            due_at=body.due_at,
            time_limit_seconds=body.time_limit_seconds,
            max_attempts=body.max_attempts,
            allow_late_submission=body.allow_late_submission,
        )
        session.add(assignment)
    return {"id": str(assignment.id), "status": assignment.status}


@router.post("/assignments/{assignment_id}/publish")
async def publish_assignment(
    assignment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_CREATE")
    assignment = session.scalar(
        select(Assignment).where(Assignment.id == assignment_id).with_for_update()
    )
    if assignment is None:
        fail(404, "NOT_FOUND")
    if assignment.status == "PUBLISHED":
        return {"id": str(assignment.id), "status": assignment.status}
    if assignment.status != "DRAFT":
        fail(409, "ASSIGNMENT_NOT_DRAFT")
    with transaction(session):
        assignment.status = "PUBLISHED"
        event = OutboxEvent(
            event_id=uuid4(),
            event_type="learning.assignment_published",
            payload={
                "assignment_id": str(assignment.id),
                "classroom_id": str(assignment.classroom_id),
            },
        )
        session.add(event)
    return {"id": str(assignment.id), "status": assignment.status}


def assignment_read(assignment: Assignment) -> dict[str, Any]:
    return {
        "id": str(assignment.id),
        "classroom_id": str(assignment.classroom_id),
        "assessment_version_id": str(assignment.assessment_version_id),
        "opens_at": assignment.opens_at,
        "due_at": assignment.due_at,
        "time_limit_seconds": assignment.time_limit_seconds,
        "max_attempts": assignment.max_attempts,
        "allow_late_submission": assignment.allow_late_submission,
        "status": assignment.status,
    }


@router.get("/classrooms/{classroom_id}/assignments")
async def list_assignments(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    action = "ASSIGNMENT_SUBMIT" if "STUDENT" in user.roles else "ASSIGNMENT_CREATE"
    await authorize(request, user, session, classroom_id, action)
    statement = select(Assignment).where(Assignment.classroom_id == classroom_id)
    if "STUDENT" in user.roles:
        statement = statement.where(Assignment.status == "PUBLISHED")
    rows = session.scalars(statement.order_by(Assignment.created_at.desc())).all()
    return {"items": [assignment_read(assignment) for assignment in rows]}


@router.get("/assignments/{assignment_id}")
async def get_assignment(
    assignment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    action = "ASSIGNMENT_SUBMIT" if "STUDENT" in user.roles else "ASSIGNMENT_CREATE"
    await authorize(request, user, session, assignment.classroom_id, action)
    assignment = session.get(Assignment, assignment_id)
    if "STUDENT" in user.roles and assignment.status != "PUBLISHED":
        fail(404, "NOT_FOUND")
    return assignment_read(assignment)


@router.post("/assignments/{assignment_id}/close")
async def close_assignment(
    assignment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_CREATE")
    assignment = session.scalar(
        select(Assignment).where(Assignment.id == assignment_id).with_for_update()
    )
    if assignment is None:
        fail(404, "NOT_FOUND")
    if assignment.status == "CLOSED":
        return {"id": str(assignment.id), "status": assignment.status}
    if assignment.status != "PUBLISHED":
        fail(409, "ASSIGNMENT_NOT_PUBLISHED")
    with transaction(session):
        assignment.status = "CLOSED"
    return {"id": str(assignment.id), "status": assignment.status}


def _item_rows(session: Session, version_id: UUID):
    return session.execute(
        select(AssessmentItem, QuestionVersion, Question)
        .join(QuestionVersion, AssessmentItem.question_version_id == QuestionVersion.id)
        .join(Question, QuestionVersion.question_id == Question.id)
        .where(AssessmentItem.assessment_version_id == version_id)
        .order_by(AssessmentItem.position)
    ).all()


@router.post("/assignments/{assignment_id}/attempts", status_code=201)
async def start_attempt(
    assignment_id: UUID,
    request: Request,
    response: Response,
    user: CorePrincipal = User,
    session: Session = DB,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    assignment = session.scalar(
        select(Assignment).where(Assignment.id == assignment_id).with_for_update()
    )
    if assignment is None or assignment.status != "PUBLISHED":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
    assignment = session.scalar(
        select(Assignment).where(Assignment.id == assignment_id).with_for_update()
    )
    if assignment is None or assignment.status != "PUBLISHED":
        fail(404, "NOT_FOUND")
    if not idempotency_key or len(idempotency_key) > 160:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    existing = session.scalar(select(Attempt).where(Attempt.idempotency_key == idempotency_key))
    if existing:
        if existing.user_id != user.sub or existing.assignment_id != assignment_id:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return {
            "id": str(existing.id),
            "status": existing.status,
            "expires_at": existing.expires_at,
        }
    now = datetime.now(UTC)
    if assignment.opens_at and now < assignment.opens_at:
        fail(409, "NOT_OPEN")
    if assignment.due_at and now > assignment.due_at:
        fail(409, "DEADLINE_PASSED")
    # The assignment row lock serializes concurrent starts across the same policy.
    count = len(
        session.scalars(
            select(Attempt.id).where(
                Attempt.user_id == user.sub, Attempt.assignment_id == assignment.id
            )
        ).all()
    )
    if count >= assignment.max_attempts:
        fail(409, "ATTEMPTS_EXHAUSTED")
    rows = _item_rows(session, assignment.assessment_version_id)
    if not rows:
        fail(409, "ASSESSMENT_EMPTY")
    version = session.get(AssessmentVersion, assignment.assessment_version_id)
    policy = version.policy if version else {}
    if policy.get("shuffle_questions"):
        SystemRandom().shuffle(rows)
    option_order: dict[str, list[Any]] = {}
    if policy.get("shuffle_options"):
        for item, question_version, _ in rows:
            options = question_version.content.get("options")
            if isinstance(options, list):
                shuffled = list(options)
                SystemRandom().shuffle(shuffled)
                option_order[str(item.id)] = shuffled
    expires_at = (
        now + timedelta(seconds=assignment.time_limit_seconds)
        if assignment.time_limit_seconds
        else None
    )
    if expires_at is not None and assignment.due_at and not assignment.allow_late_submission:
        expires_at = min(expires_at, assignment.due_at)
    with transaction(session):
        attempt = Attempt(
            user_id=user.sub,
            assignment_id=assignment.id,
            assessment_version_id=assignment.assessment_version_id,
            idempotency_key=idempotency_key,
            status="IN_PROGRESS",
            started_at=now,
            expires_at=expires_at,
            question_order=[str(row[0].id) for row in rows],
            option_order=option_order,
        )
        session.add(attempt)
    response.headers["Cache-Control"] = "no-store"
    return {
        "id": str(attempt.id),
        "status": attempt.status,
        "expires_at": attempt.expires_at,
        "items": [
            {
                "item_id": str(i.id),
                "type": q.type,
                "content": _attempt_content(i, v, attempt.option_order),
                "max_score": str(i.max_score),
            }
            for i, v, q in rows
        ],
    }


def _attempt_content(item: AssessmentItem, version: QuestionVersion, option_order: dict):
    content = _public_content(version.content)
    order = option_order.get(str(item.id))
    if order is not None:
        content["options"] = order
    return content


def get_attempt(session: Session, attempt_id: UUID, user: CorePrincipal):
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    if attempt.user_id != user.sub:
        fail(403, "FORBIDDEN")
    return attempt


@router.get("/attempts/{attempt_id}")
async def resume_attempt(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = get_attempt(session, attempt_id, user)
    if attempt.assignment_id:
        assignment = session.get(Assignment, attempt.assignment_id)
        await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
        attempt = session.get(Attempt, attempt_id)
    else:
        version = session.get(AssessmentVersion, attempt.assessment_version_id)
        assessment = session.get(Assessment, version.assessment_id)
        await authorize(request, user, session, assessment.classroom_id, "PRACTICE_ACCESS")
        attempt = session.get(Attempt, attempt_id)
    saved = {
        str(answer.assessment_item_id): {"answer": answer.answer, "revision": answer.revision}
        for answer in session.scalars(
            select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
        )
    }
    by_id = {
        str(item.id): (item, version, question)
        for item, version, question in _item_rows(session, attempt.assessment_version_id)
    }
    ordered_ids = attempt.question_order or list(by_id)
    return {
        "id": str(attempt.id),
        "status": attempt.status,
        "started_at": attempt.started_at,
        "expires_at": attempt.expires_at,
        "submitted_at": attempt.submitted_at,
        "answers": saved,
        "items": [
            {
                "item_id": item_id,
                "type": by_id[item_id][2].type,
                "content": _attempt_content(
                    by_id[item_id][0], by_id[item_id][1], attempt.option_order
                ),
                "max_score": str(by_id[item_id][0].max_score),
            }
            for item_id in ordered_ids
            if item_id in by_id
        ],
    }


@router.put("/attempts/{attempt_id}/answers/{item_id}")
async def save_answer(
    attempt_id: UUID,
    item_id: UUID,
    body: AnswerInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    attempt = get_attempt(session, attempt_id, user)
    if attempt.status != "IN_PROGRESS":
        fail(409, "ATTEMPT_LOCKED")
    now = datetime.now(UTC)
    assignment = session.get(Assignment, attempt.assignment_id) if attempt.assignment_id else None
    if assignment:
        await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
        assignment = session.get(Assignment, attempt.assignment_id)
    else:
        version = session.get(AssessmentVersion, attempt.assessment_version_id)
        practice = session.get(Assessment, version.assessment_id)
        await authorize(request, user, session, practice.classroom_id, "PRACTICE_ACCESS")
    attempt = session.scalar(select(Attempt).where(Attempt.id == attempt_id).with_for_update())
    if attempt is None:
        fail(404, "NOT_FOUND")
    if attempt.user_id != user.sub:
        fail(403, "FORBIDDEN")
    if attempt.expires_at and now >= attempt.expires_at:
        await _submit_expired(session, attempt, assignment)
        fail(409, "ATTEMPT_EXPIRED")
    if (
        assignment
        and assignment.due_at
        and now > assignment.due_at
        and not assignment.allow_late_submission
    ):
        fail(409, "DEADLINE_PASSED")
    item = session.scalar(
        select(AssessmentItem).where(
            AssessmentItem.id == item_id,
            AssessmentItem.assessment_version_id == attempt.assessment_version_id,
        )
    )
    if item is None:
        fail(404, "ITEM_NOT_FOUND")
    with transaction(session):
        answer = session.scalar(
            select(AttemptAnswer)
            .where(
                AttemptAnswer.attempt_id == attempt.id, AttemptAnswer.assessment_item_id == item.id
            )
            .with_for_update()
        )
        current = answer.revision if answer else 0
        if body.revision != current:
            fail(409, "REVISION_CONFLICT")
        if answer:
            answer.answer = body.answer
            answer.revision += 1
            answer.saved_at = now
        else:
            answer = AttemptAnswer(
                attempt_id=attempt.id,
                assessment_item_id=item.id,
                answer=body.answer,
                revision=1,
                saved_at=now,
            )
            session.add(answer)
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    result = {"item_id": str(item.id), "revision": answer.revision, "saved_at": now}
    if assessment.type == "PRACTICE":
        qv = session.get(QuestionVersion, item.question_version_id)
        question = session.get(Question, qv.question_id)
        score = _grade_objective(question.type, qv.answer_key, body.answer, item.max_score)
        explanation = qv.content.get("explanation")
        result["feedback"] = {
            "correct": score == item.max_score,
            "score": str(score),
            "explanation": explanation,
        }
    return result


def _grade_objective(qtype: str, key: dict | None, answer: dict, max_score: Decimal) -> Decimal:
    if qtype == "SHORT_ESSAY" or key is None:
        return Decimal(0)
    expected = key.get("selected_options", key.get("value"))
    actual = answer.get("selected_options", answer.get("value"))
    if qtype == "MULTIPLE_CHOICE":
        matches = (
            isinstance(expected, list) and isinstance(actual, list) and set(expected) == set(actual)
        )
    else:
        matches = type(expected) is type(actual) and expected == actual
    return max_score if matches else Decimal(0)


def _autograde(session: Session, attempt: Attempt, now: datetime):
    answers = {
        a.assessment_item_id: a
        for a in session.scalars(
            select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
        ).all()
    }
    for item, version, question in _item_rows(session, attempt.assessment_version_id):
        if question.type == "SHORT_ESSAY":
            continue
        score = _grade_objective(
            question.type,
            version.answer_key,
            answers.get(item.id).answer if item.id in answers else {},
            item.max_score,
        )
        grade = session.scalar(
            select(Grade)
            .where(Grade.attempt_id == attempt.id, Grade.assessment_item_id == item.id)
            .with_for_update()
        )
        if grade is None:
            session.add(
                Grade(
                    attempt_id=attempt.id,
                    assessment_item_id=item.id,
                    score=score,
                    graded_by=None,
                    confirmed_at=now,
                )
            )
        else:
            grade.score = score
            grade.confirmed_at = now
    count = len(_item_rows(session, attempt.assessment_version_id))
    graded = len(session.scalars(select(Grade.id).where(Grade.attempt_id == attempt.id)).all())
    attempt.status = "GRADED" if count == graded else "GRADING"


def _submit_expired(session: Session, attempt: Attempt, assignment: Assignment | None):
    with transaction(session):
        attempt.status = "SUBMITTED"
        attempt.submitted_at = datetime.now(UTC)
        _autograde(session, attempt, attempt.submitted_at)
        session.add(
            OutboxEvent(
                event_id=uuid4(),
                event_type="learning.submission_received",
                payload={
                    "attempt_id": str(attempt.id),
                    "classroom_id": str(assignment.classroom_id) if assignment else None,
                },
            )
        )


@router.post("/attempts/{attempt_id}/submit")
async def submit_attempt(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = get_attempt(session, attempt_id, user)
    if attempt.status in {"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}:
        return {"id": str(attempt.id), "status": attempt.status}
    assignment = session.get(Assignment, attempt.assignment_id) if attempt.assignment_id else None
    if attempt.assignment_id:
        await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
    else:
        version = session.get(AssessmentVersion, attempt.assessment_version_id)
        practice = session.get(Assessment, version.assessment_id)
        await authorize(request, user, session, practice.classroom_id, "PRACTICE_ACCESS")
    assignment = session.get(Assignment, attempt.assignment_id) if attempt.assignment_id else None
    attempt = session.scalar(select(Attempt).where(Attempt.id == attempt_id).with_for_update())
    if attempt is None:
        fail(404, "NOT_FOUND")
    if attempt.status != "IN_PROGRESS":
        return {"id": str(attempt.id), "status": attempt.status}
    now = datetime.now(UTC)
    if attempt.expires_at and now > attempt.expires_at:
        now = attempt.expires_at
    if (
        assignment
        and assignment.due_at
        and now > assignment.due_at
        and not assignment.allow_late_submission
    ):
        fail(409, "DEADLINE_PASSED")
    with transaction(session):
        attempt.status = "SUBMITTED"
        attempt.submitted_at = now
        _autograde(session, attempt, now)
        session.add(
            OutboxEvent(
                event_id=uuid4(),
                event_type="learning.submission_received",
                payload={
                    "attempt_id": str(attempt.id),
                    "classroom_id": str(assignment.classroom_id) if assignment else None,
                },
            )
        )
    return {"id": str(attempt.id), "status": attempt.status}


@router.post("/attempts/{attempt_id}/grade")
async def grade_attempt(
    attempt_id: UUID,
    body: GradeInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    attempt = session.scalar(select(Attempt).where(Attempt.id == attempt_id).with_for_update())
    if attempt is None:
        fail(404, "NOT_FOUND")
    if attempt.status not in {"SUBMITTED", "GRADING", "GRADED"}:
        fail(409, "ATTEMPT_NOT_SUBMITTED")
    rows = {
        item.id: item
        for item, _, q in _item_rows(session, attempt.assessment_version_id)
        if q.type == "SHORT_ESSAY"
    }
    if not set(body.grades).issubset(rows):
        fail(422, "GRADE_ITEM_INVALID")
    now = datetime.now(UTC)
    with transaction(session):
        for item_id, score in body.grades.items():
            item = rows[item_id]
            if score < 0 or score > item.max_score:
                fail(422, "GRADE_OUT_OF_RANGE")
            grade = session.scalar(
                select(Grade)
                .where(Grade.attempt_id == attempt.id, Grade.assessment_item_id == item_id)
                .with_for_update()
            )
            old = grade.score if grade else None
            if grade is None:
                grade = Grade(
                    attempt_id=attempt.id,
                    assessment_item_id=item_id,
                    score=score,
                    feedback=None,
                    graded_by=user.sub,
                    confirmed_at=now,
                )
                session.add(grade)
                session.flush()
            else:
                grade.score = score
                grade.graded_by = user.sub
                grade.confirmed_at = now
            session.add(
                GradeHistory(
                    grade_id=grade.id,
                    old_score=old,
                    new_score=score,
                    reason=body.reason or "Teacher grading",
                    changed_by=user.sub,
                    changed_at=now,
                )
            )
        total = len(_item_rows(session, attempt.assessment_version_id))
        graded = len(session.scalars(select(Grade.id).where(Grade.attempt_id == attempt.id)).all())
        attempt.status = "GRADED" if total == graded else "GRADING"
    return {"attempt_id": str(attempt.id), "status": attempt.status}


@router.get("/attempts/{attempt_id}/result")
async def get_result(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    owner = attempt.user_id == user.sub
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    if attempt.assignment_id:
        assignment = session.get(Assignment, attempt.assignment_id)
        if owner:
            await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
        elif "LECTURER" in user.roles:
            await authorize(request, user, session, assignment.classroom_id, "GRADE_MANAGE")
        else:
            fail(403, "FORBIDDEN")
    elif not owner:
        fail(403, "FORBIDDEN")
    if attempt.status != "PUBLISHED" and owner:
        fail(403, "RESULT_NOT_PUBLISHED")
    grades = session.scalars(select(Grade).where(Grade.attempt_id == attempt.id)).all()
    score = _score_ten(session, attempt) if attempt.status == "PUBLISHED" else None
    scoring = version.policy.get("attempt_scoring", "LATEST")
    selected_score = score
    if attempt.assignment_id and score is not None:
        published_attempts = session.scalars(
            select(Attempt)
            .where(
                Attempt.assignment_id == attempt.assignment_id,
                Attempt.user_id == attempt.user_id,
                Attempt.status == "PUBLISHED",
            )
            .order_by(Attempt.started_at, Attempt.id)
        ).all()
        scores = [
            value
            for candidate in published_attempts
            if (value := _score_ten(session, candidate)) is not None
        ]
        if scores:
            selected_score = {
                "BEST": max(scores),
                "LATEST": scores[-1],
                "AVERAGE": (sum(scores, Decimal(0)) / len(scores)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            }.get(scoring, score)
    return {
        "attempt_id": str(attempt.id),
        "status": attempt.status,
        "grades": [
            {"item_id": str(g.assessment_item_id), "score": str(g.score), "feedback": g.feedback}
            for g in grades
        ],
        "score_10": score,
        "selected_score_10": selected_score,
    }


def _score_ten(session: Session, attempt: Attempt) -> Decimal | None:
    grades = session.scalars(select(Grade).where(Grade.attempt_id == attempt.id)).all()
    possible = sum(
        (session.get(AssessmentItem, grade.assessment_item_id).max_score for grade in grades),
        Decimal(0),
    )
    if possible <= 0:
        return None
    earned = sum((grade.score for grade in grades), Decimal(0))
    return (Decimal(10) * earned / possible).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@router.post("/attempts/{attempt_id}/publish-result")
async def publish_result(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = session.scalar(select(Attempt).where(Attempt.id == attempt_id).with_for_update())
    if attempt is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    if assessment.type == "ASSESSMENT":
        await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_APPROVE")
    attempt = session.scalar(select(Attempt).where(Attempt.id == attempt_id).with_for_update())
    if attempt is None:
        fail(404, "NOT_FOUND")
    if attempt.status == "PUBLISHED":
        return {"status": attempt.status}
    if attempt.status != "GRADED":
        fail(409, "GRADING_INCOMPLETE")
    now = datetime.now(UTC)
    with transaction(session):
        attempt.status = "PUBLISHED"
        for grade in session.scalars(
            select(Grade).where(Grade.attempt_id == attempt.id).with_for_update()
        ).all():
            grade.published_at = now
        session.add(
            OutboxEvent(
                event_id=uuid4(),
                event_type="learning.grade_published",
                payload={
                    "attempt_id": str(attempt.id),
                    "classroom_id": str(assessment.classroom_id),
                },
            )
        )
    return {"status": attempt.status}


@router.patch("/grades/{grade_id}")
async def amend_grade(
    grade_id: UUID,
    body: GradeInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if len(body.grades) != 1:
        fail(422, "ONE_GRADE_REQUIRED")
    grade = session.get(Grade, grade_id)
    if grade is None:
        fail(404, "NOT_FOUND")
    attempt = session.get(Attempt, grade.attempt_id)
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    grade = session.scalar(select(Grade).where(Grade.id == grade_id).with_for_update())
    if grade is None:
        fail(404, "NOT_FOUND")
    if grade.published_at:
        await authorize(request, user, session, assessment.classroom_id, "GRADE_CORRECTION_APPROVE")
        if not body.reason:
            fail(422, "CORRECTION_REASON_REQUIRED")
        grade = session.scalar(select(Grade).where(Grade.id == grade_id).with_for_update())
        if grade is None:
            fail(404, "NOT_FOUND")
    item_id, score = next(iter(body.grades.items()))
    if item_id != grade.assessment_item_id:
        fail(422, "GRADE_ITEM_INVALID")
    item = session.get(AssessmentItem, item_id)
    if score < 0 or score > item.max_score:
        fail(422, "GRADE_OUT_OF_RANGE")
    now, old = datetime.now(UTC), grade.score
    was_published = grade.published_at is not None
    with transaction(session):
        grade.score = score
        grade.graded_by = user.sub
        grade.confirmed_at = now
        session.add(
            GradeHistory(
                grade_id=grade.id,
                old_score=old,
                new_score=score,
                reason=body.reason or "Teacher grading",
                changed_by=user.sub,
                changed_at=now,
            )
        )
        if was_published:
            session.add(
                OutboxEvent(
                    event_id=uuid4(),
                    event_type="learning.grade_updated",
                    payload={
                        "attempt_id": str(attempt.id),
                        "classroom_id": str(assessment.classroom_id),
                    },
                )
            )
    return {"id": str(grade.id), "score": str(grade.score)}


@router.post("/classrooms/{classroom_id}/practice-sessions", status_code=201)
async def start_practice(
    classroom_id: UUID,
    body: AssessmentInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "PRACTICE_ACCESS")
    questions = session.scalars(
        select(Question).where(
            Question.id.in_(body.item_ids),
            Question.classroom_id == classroom_id,
            Question.status == "ACTIVE",
        )
    ).all()
    if len(questions) != len(set(body.item_ids)):
        fail(422, "INVALID_QUESTION")
    with transaction(session):
        assessment = Assessment(
            classroom_id=classroom_id,
            creator_id=user.sub,
            type="PRACTICE",
            title="Practice",
            status="PUBLISHED",
        )
        session.add(assessment)
        session.flush()
        version = AssessmentVersion(
            assessment_id=assessment.id,
            version_number=1,
            policy={"answer_visibility": "AFTER_ANSWER", "ai_policy": "DISABLED"},
            published_at=datetime.now(UTC),
        )
        session.add(version)
        session.flush()
        for position, question in enumerate(questions):
            qv = session.get(QuestionVersion, question.current_version_id)
            session.add(
                AssessmentItem(
                    assessment_version_id=version.id,
                    question_version_id=qv.id,
                    position=position,
                    max_score=qv.max_score,
                )
            )
        assessment.current_version_id = version.id
        attempt = Attempt(
            user_id=user.sub,
            assignment_id=None,
            assessment_version_id=version.id,
            idempotency_key=f"practice:{uuid4()}",
            status="IN_PROGRESS",
            started_at=datetime.now(UTC),
            expires_at=None,
            question_order=[],
            option_order={},
        )
        session.add(attempt)
        session.flush()
        attempt.question_order = [str(i.id) for i, _, _ in _item_rows(session, version.id)]
    return {"session_id": str(assessment.id), "attempt_id": str(attempt.id)}


@router.get("/classrooms/{classroom_id}/analytics")
async def classroom_analytics(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
    rows = session.execute(
        select(Attempt.id, Attempt.status, Grade.score, AssessmentItem.max_score)
        .join(Assignment, Attempt.assignment_id == Assignment.id)
        .outerjoin(Grade, Grade.attempt_id == Attempt.id)
        .outerjoin(AssessmentItem, Grade.assessment_item_id == AssessmentItem.id)
        .where(Assignment.classroom_id == classroom_id)
    ).all()
    per_attempt: dict[UUID, tuple[str, Decimal, Decimal]] = {}
    for attempt_id, status, score, max_score in rows:
        prior_status, points, possible = per_attempt.get(
            attempt_id, (status, Decimal(0), Decimal(0))
        )
        if score is not None and max_score is not None:
            points += score
            possible += max_score
        per_attempt[attempt_id] = prior_status, points, possible
    published_scores = [
        Decimal(10) * points / possible
        for status, points, possible in per_attempt.values()
        if status == "PUBLISHED" and possible > 0
    ]
    return {
        "attempts": len(per_attempt),
        "published_attempts": len(published_scores),
        "average_score_10": (
            str(sum(published_scores, Decimal(0)) / len(published_scores))
            if published_scores
            else None
        ),
        "completion": None,
        "completion_evidence": "ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE",
        "evidence": "AVAILABLE" if published_scores else "INSUFFICIENT_DATA",
    }


class PolicyCheck(BaseModel):
    user_id: UUID
    classroom_id: UUID
    action: str = Field(min_length=1, max_length=80)


@internal_router.post("/internal/v1/assessment-policy/check")
async def assessment_policy_check(
    body: PolicyCheck,
    request: Request,
    _service=AI_SERVICE,
    session: Session = DB,
):
    if body.action != "AI_TUTOR":
        return {"policy": "BLOCK", "reason": "UNSUPPORTED_POLICY_ACTION"}
    now = datetime.now(UTC)
    active = session.scalar(
        select(Attempt.id)
        .join(Assignment, Attempt.assignment_id == Assignment.id)
        .join(AssessmentVersion, Assignment.assessment_version_id == AssessmentVersion.id)
        .join(Assessment, AssessmentVersion.assessment_id == Assessment.id)
        .where(
            Attempt.user_id == body.user_id,
            Assignment.classroom_id == body.classroom_id,
            Assessment.status == "PUBLISHED",
            Assessment.type == "ASSESSMENT",
            AssessmentVersion.published_at.is_not(None),
            Attempt.status == "IN_PROGRESS",
            Attempt.started_at <= now,
            or_(Attempt.expires_at.is_(None), Attempt.expires_at > now),
            or_(Assignment.opens_at.is_(None), Assignment.opens_at <= now),
            or_(
                Assignment.due_at.is_(None),
                Assignment.due_at >= now,
                Assignment.allow_late_submission.is_(True),
            ),
        )
        .limit(1)
    )
    if active:
        return {"policy": "BLOCK", "reason": "OFFICIAL_ASSESSMENT_IN_PROGRESS"}
    # Class-side access remains a separate fail-closed check; it does not decide D6.
    try:
        allowed = await request.app.state.core_authorization_client.check(
            user_id=body.user_id,
            classroom_id=body.classroom_id,
            action="ASSIGNMENT_SUBMIT",
            correlation_id=getattr(request.state, "correlation_id", None),
        )
    except CoreClientError:
        return {"policy": "BLOCK", "reason": "CURRENT_CLASS_ACCESS_UNVERIFIED"}
    if not allowed:
        return {"policy": "BLOCK", "reason": "CURRENT_CLASS_ACCESS_UNVERIFIED"}
    return {"policy": "ALLOW", "reason": "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS"}
