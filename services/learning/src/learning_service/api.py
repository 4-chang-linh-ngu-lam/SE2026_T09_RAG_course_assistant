"""Public Learning API. All identities and class permissions are verified by Core."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from secrets import SystemRandom
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from learning_service.auth import authorize, require_user
from learning_service.core_clients import CoreClientError, CorePrincipal
from learning_service.db import get_db, transaction
from learning_service.document_source_client import (
    DocumentSourceReference,
    DocumentSourceRejected,
    DocumentSourceUnavailable,
    LearningDocumentSourceClient,
)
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
    QuestionTopic,
    QuestionVersion,
    Topic,
)

router = APIRouter(prefix="/api/v1")
internal_router = APIRouter()
User = Depends(require_user)
DB = Depends(get_db)
AI_SERVICE = Depends(
    require_service_jwt(scopes={"learning:assessment-policy:check"}, callers={"ai"})
)


class RecommendationItem(BaseModel):
    topic: str
    source_type: Literal["PRACTICE", "OFFICIAL"]
    distinct_question_count: int = Field(ge=0)
    evidence_status: Literal["AVAILABLE", "INSUFFICIENT_DATA"]
    score_percent: str | None = None
    action: Literal["REVIEW", "REINFORCE", "ADVANCED"] | None = None


class RecommendationsResponse(BaseModel):
    as_of: datetime
    window_start: datetime
    window_days: int
    evidence_status: Literal["AVAILABLE", "INSUFFICIENT_DATA"]
    items: list[RecommendationItem]


class SchoolAnalyticsResponse(BaseModel):
    as_of: datetime
    class_count: int = Field(ge=0)
    attempts: int = Field(ge=0)
    published_attempts: int = Field(ge=0)
    average_score_10: str | None = None
    evidence_status: Literal["AVAILABLE", "INSUFFICIENT_DATA"]


def _utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class QuestionInput(BaseModel):
    type: str = Field(pattern="^(SINGLE_CHOICE|MULTIPLE_CHOICE|TRUE_FALSE|SHORT_ESSAY)$")
    content: dict[str, Any]
    answer_key: dict[str, Any] | None = None
    rubric: dict[str, Any] | None = None
    difficulty: Literal["biet", "hieu", "van_dung"] | None = None
    source_refs: list[dict[str, Any]] = Field(default_factory=list)
    max_score: Decimal = Field(gt=0, le=Decimal(1000))

    @model_validator(mode="after")
    def validate_answer(self):
        if not isinstance(self.content.get("prompt"), str) or not self.content["prompt"].strip():
            raise ValueError("Question prompt is required")
        if self.type == "SHORT_ESSAY":
            if self.answer_key is not None or self.rubric is None:
                raise ValueError("SHORT_ESSAY requires rubric and cannot expose an answer key")
        elif self.answer_key is None:
            raise ValueError("Objective questions require an answer key")
        elif self.type in {"SINGLE_CHOICE", "MULTIPLE_CHOICE"}:
            options = self.content.get("options")
            if not isinstance(options, list) or len(options) < 2:
                raise ValueError("Choice questions require at least two options")
            option_ids = [item.get("id") for item in options if isinstance(item, dict)]
            if len(option_ids) != len(options) or any(not isinstance(value, str) or not value for value in option_ids) or len(set(option_ids)) != len(option_ids) or any(not isinstance(item.get("text"), str) or not item["text"].strip() for item in options):
                raise ValueError("Choice options require unique identifiers and nonempty text")
            if self.type == "SINGLE_CHOICE" and (not isinstance(self.answer_key.get("value"), str) or self.answer_key["value"] not in option_ids):
                raise ValueError("Single-choice answer must reference an option")
            if self.type == "MULTIPLE_CHOICE":
                selected = self.answer_key.get("selected_options")
                if not isinstance(selected, list) or not selected or any(not isinstance(value, str) for value in selected) or len(set(selected)) != len(selected) or not set(selected).issubset(option_ids):
                    raise ValueError("Multiple-choice answer must reference unique options")
        elif self.type == "TRUE_FALSE":
            statements = self.content.get("statements")
            answer = self.answer_key.get("value")
            if not isinstance(statements, list) or not statements or not isinstance(answer, dict):
                raise ValueError("True-false questions require statements and keyed answers")
            statement_ids = [item.get("id") for item in statements if isinstance(item, dict)]
            if len(statement_ids) != len(statements) or any(not isinstance(value, str) or not value for value in statement_ids) or len(set(statement_ids)) != len(statement_ids):
                raise ValueError("True-false statement identifiers must be unique")
            if set(answer) != set(statement_ids) or any(type(value) is not bool for value in answer.values()):
                raise ValueError("True-false answers must provide one boolean for each statement")
        return self


class AssessmentInput(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    type: str = Field(default="ASSESSMENT", pattern="^(ASSESSMENT|ASSIGNMENT|PRACTICE)$")
    policy: dict[str, Any] = Field(default_factory=dict)
    item_ids: list[UUID] = Field(min_length=1)


class AssessmentDraftCreate(BaseModel):
    title: str = Field(default="Bài kiểm tra mới", min_length=1, max_length=300)


class AssessmentDraftSettings(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    code: str = Field(default="", max_length=40)
    opens_at: datetime | None = None
    closes_at: datetime | None = None
    results_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, gt=0, le=1440)
    max_attempts: int | None = Field(default=None, gt=0, le=100)
    grading_policy: str | None = Field(default=None, pattern="^(BEST|LATEST|AVERAGE)$")
    shuffle_questions: bool = False
    shuffle_options: bool = False

    @model_validator(mode="after")
    def validate_times(self):
        for value in (self.opens_at, self.closes_at, self.results_at):
            if value is not None and value.utcoffset() is None:
                raise ValueError("Assessment timestamps must include a timezone")
        if self.opens_at and self.closes_at and self.closes_at <= self.opens_at:
            raise ValueError("Assessment close must follow its open time")
        return self


class AssessmentDraftQuestion(QuestionInput):
    id: UUID
    ai_proposed: bool = False


class AssessmentDraftSave(BaseModel):
    expected_revision: int = Field(ge=1)
    settings: AssessmentDraftSettings
    questions: list[AssessmentDraftQuestion] = Field(min_length=1, max_length=100)


class AssessmentReviewInput(BaseModel):
    expected_revision: int = Field(ge=1)
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    reason: str = Field(min_length=1, max_length=2000)


class RevisionInput(BaseModel):
    expected_revision: int = Field(ge=1)


def _assessment_policy(settings: AssessmentDraftSettings, previous: dict[str, Any], reviewed: list[str]) -> dict[str, Any]:
    values = {
        "assessment_code": settings.code,
        "opens_at": settings.opens_at.isoformat() if settings.opens_at else None,
        "closes_at": settings.closes_at.isoformat() if settings.closes_at else None,
        "results_at": settings.results_at.isoformat() if settings.results_at else None,
        "duration_minutes": settings.duration_minutes,
        "max_attempts": settings.max_attempts,
        "attempt_scoring": settings.grading_policy,
        "shuffle_questions": settings.shuffle_questions,
        "shuffle_options": settings.shuffle_options,
        "reviewed_question_ids": reviewed,
        "submitted_for_approval": previous.get("submitted_for_approval", False),
        "rejection_reason": None,
    }
    return {key: value for key, value in values.items() if value is not None}


def _same_question_version(version: QuestionVersion, body: AssessmentDraftQuestion) -> bool:
    return (
        version.content == body.content
        and version.answer_key == body.answer_key
        and version.rubric == body.rubric
        and version.source_refs == body.source_refs
        and version.max_score == body.max_score
        and version.difficulty == body.difficulty
    )


class AssignmentInput(BaseModel):
    opens_at: datetime | None = None
    due_at: datetime | None = None
    time_limit_seconds: int | None = Field(default=None, gt=0, le=86400)
    max_attempts: int = Field(default=1, gt=0, le=100)
    allow_late_submission: bool = False

    @model_validator(mode="after")
    def validate_schedule(self):
        for field_name in ("opens_at", "due_at"):
            timestamp = getattr(self, field_name)
            if timestamp is not None and timestamp.utcoffset() is None:
                raise ValueError("Assignment timestamps must include a timezone")
            if timestamp is not None:
                setattr(self, field_name, timestamp.astimezone(UTC))
        if self.opens_at and self.due_at and self.due_at <= self.opens_at:
            raise ValueError("Assignment deadline must follow its opening time")
        return self


class AssignmentPublishInput(AssignmentInput):
    assessment_id: UUID


class AnswerInput(BaseModel):
    answer: dict[str, Any]
    revision: int = Field(ge=0)


class GradeInput(BaseModel):
    grades: dict[UUID, Decimal]
    reason: str | None = Field(default=None, max_length=2000)
    feedback: str | None = Field(default=None, max_length=4000)
    expected_grade_version: int | None = Field(default=None, ge=0)


class QuestionGenerationInput(BaseModel):
    question_count: int = Field(ge=1, le=50)
    question_types: list[Literal["SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "SHORT_ESSAY"]] = Field(min_length=1, max_length=5)
    difficulty: Literal["biet", "hieu", "van_dung"]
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


def _require_ai_job_available(request: Request):
    configuration = request.app.state.configuration
    if configuration.ai_mode == "mock" and configuration.environment == "testing":
        return
    if configuration.ai_mode == "http" and configuration.ai_api_url:
        return
    fail(503, "AI_UNAVAILABLE")


def _document_source_client(request: Request) -> LearningDocumentSourceClient:
    client = getattr(request.app.state, "document_source_client", None)
    if client is None or not callable(getattr(client, "validate_references", None)):
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    return client


def _correlation_id(request: Request) -> UUID:
    value = getattr(request.state, "correlation_id", None)
    return value if isinstance(value, UUID) else uuid4()


async def _validate_document_sources(
    request: Request, classroom_id: UUID, raw_references: list[dict[str, Any]]
) -> list[DocumentSourceReference]:
    if not raw_references:
        return []
    try:
        references = [
            DocumentSourceReference.model_validate(
                {
                    "document_id": raw["document_id"],
                    "version_id": raw["version_id"],
                    "index_ref": raw["index_ref"],
                }
            )
            for raw in raw_references
        ]
    except (KeyError, TypeError, ValidationError):
        fail(422, "DOCUMENT_SOURCE_REFERENCE_INVALID")
    if len({item.version_id for item in references}) != len(references):
        fail(422, "DOCUMENT_SOURCE_REFERENCE_INVALID")
    client = _document_source_client(request)
    try:
        valid = await client.validate_references(
            classroom_id, references, _correlation_id(request)
        )
    except DocumentSourceRejected:
        fail(403, "DOCUMENT_SOURCE_FORBIDDEN")
    except DocumentSourceUnavailable:
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    if not valid:
        fail(403, "DOCUMENT_SOURCE_REVOKED")
    return references


async def _core_class_grade(request: Request, user: CorePrincipal, classroom_id: UUID) -> int:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, access_token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not access_token:
        fail(401, "UNAUTHENTICATED")
    try:
        return await request.app.state.core_authorization_client.classroom_grade(
            classroom_id,
            user,
            access_token,
            _correlation_id(request),
        )
    except CoreClientError:
        fail(503, "CORE_CLASS_INFORMATION_UNAVAILABLE")


async def _resolve_requested_document_sources(
    request: Request, classroom_id: UUID, document_version_ids: list[UUID]
) -> list[dict[str, str]]:
    if not document_version_ids:
        return []
    if len(document_version_ids) != len(set(document_version_ids)):
        fail(422, "DOCUMENT_SOURCE_REFERENCE_INVALID")
    client = _document_source_client(request)
    try:
        active = await client.active_scope(classroom_id, _correlation_id(request))
        selected = [item for item in active if item.version_id in set(document_version_ids)]
        if len(selected) != len(document_version_ids):
            fail(403, "DOCUMENT_SOURCE_FORBIDDEN")
        if not await client.validate_references(classroom_id, selected, _correlation_id(request)):
            fail(403, "DOCUMENT_SOURCE_REVOKED")
    except DocumentSourceRejected:
        fail(403, "DOCUMENT_SOURCE_FORBIDDEN")
    except DocumentSourceUnavailable:
        fail(503, "DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE")
    return [item.model_dump(mode="json") for item in selected]


@router.post("/classrooms/{classroom_id}/question-generation-jobs", status_code=202)
async def create_question_generation_job(
    classroom_id: UUID,
    body: QuestionGenerationInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    _require_ai_job_available(request)
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    if user.school_id is None:
        fail(403, "FORBIDDEN")
    if not idempotency_key or len(idempotency_key) > 200:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    if not set(body.question_types).issubset(
        {"SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "SHORT_ESSAY"}
    ):
        fail(422, "QUESTION_TYPE_INVALID")
    if "SHORT_ESSAY" in body.question_types and not request.app.state.configuration.ai_short_essay_generation_enabled:
        fail(503, "SHORT_ESSAY_GENERATION_DISABLED")
    document_sources = await _resolve_requested_document_sources(
        request, classroom_id, body.document_version_ids
    )
    grade_level = await _core_class_grade(request, user, classroom_id)
    payload = {
        **body.model_dump(mode="json"),
        "classroom_id": str(classroom_id),
        "school_id": str(user.school_id),
        "requested_by": str(user.sub),
        "grade_level": grade_level,
        "document_sources": document_sources,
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
    _require_ai_job_available(request)
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    if user.school_id is None:
        fail(403, "FORBIDDEN")
    if not idempotency_key or len(idempotency_key) > 200:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    all_essay_rows = [
        (item, question_version, question)
        for item, question_version, question in _item_rows(session, attempt.assessment_version_id)
        if question.type == "SHORT_ESSAY"
    ]
    all_answers = {
        str(a.assessment_item_id): a.answer
        for a in session.scalars(
            select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
        )
    }
    essay_rows = [
        row for row in all_essay_rows if str(row[0].id) in all_answers
    ]
    if not essay_rows:
        fail(422, "ESSAY_ANSWERS_REQUIRED")
    essay = [item.id for item, _question_version, _question in essay_rows]
    essay_ids = {str(item_id) for item_id in essay}
    answers = {item_id: answer for item_id, answer in all_answers.items() if item_id in essay_ids}
    raw_document_sources = [
        source
        for _item, question_version, _question in essay_rows
        for source in question_version.source_refs or []
    ]
    source_refs = await _validate_document_sources(
        request, assessment.classroom_id, raw_document_sources
    ) if raw_document_sources else []
    essay_items = [
        {
            "item_id": str(item.id),
            "content": question_version.content,
            "rubric": question_version.rubric or body.rubric,
            "max_score": str(item.max_score),
            "answer": answers.get(str(item.id)),
        }
        for item, question_version, _question in essay_rows
    ]
    payload = {
        "attempt_id": str(attempt.id),
        "classroom_id": str(assessment.classroom_id),
        "school_id": str(user.school_id),
        "requested_by": str(user.sub),
        "rubric": body.rubric,
        "essay_item_ids": [str(i) for i in essay],
        "answers": answers,
        "essay_items": essay_items,
        "document_sources": [item.model_dump(mode="json") for item in source_refs],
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
    job = session.get(AIJob, job_id)
    if job is None or job.type != "QUESTION_GENERATION":
        fail(404, "NOT_FOUND")
    classroom_id = UUID(job.request_payload["classroom_id"])
    requested_by = job.request_payload.get("requested_by")
    result_payload = dict(job.result_payload or {})
    status = job.status
    session.rollback()
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    if requested_by != str(user.sub):
        fail(403, "FORBIDDEN")
    if status != "SUCCEEDED" or not result_payload:
        fail(409, "AI_JOB_NOT_READY")
    if result_payload.get("approved_question_ids"):
        return {
            "question_ids": result_payload["approved_question_ids"],
            "reviewed_by": str(user.sub),
        }
    proposed = result_payload.get("questions")
    if not isinstance(proposed, list) or not proposed:
        fail(422, "AI_RESULT_INVALID")
    validated = []
    try:
        for raw in proposed:
            item = QuestionInput.model_validate({**raw, "max_score": raw.get("max_score", "1")})
            validated.append(item)
    except (ValueError, TypeError):
        fail(422, "AI_RESULT_INVALID")
    for item in validated:
        await _validate_document_sources(request, classroom_id, item.source_refs)
    created = []
    with transaction(session):
        current = session.scalar(select(AIJob).where(AIJob.id == job_id).with_for_update())
        if current is None or current.type != "QUESTION_GENERATION":
            fail(404, "NOT_FOUND")
        if current.request_payload.get("requested_by") != str(user.sub):
            fail(403, "FORBIDDEN")
        if current.status != "SUCCEEDED" or current.result_payload != result_payload:
            fail(409, "AI_JOB_CHANGED")
        if current.result_payload.get("approved_question_ids"):
            return {
                "question_ids": current.result_payload["approved_question_ids"],
                "reviewed_by": str(user.sub),
            }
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
                difficulty=item.difficulty,
                source_refs=item.source_refs,
                max_score=item.max_score,
            )
            session.add(version)
            session.flush()
            question.current_version_id = version.id
            created.append(str(question.id))
        updated_result = dict(current.result_payload)
        updated_result["approved_question_ids"] = created
        updated_result["reviewed_by"] = str(user.sub)
        current.result_payload = updated_result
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
        "difficulty": v.difficulty,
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
    await _validate_document_sources(request, classroom_id, body.source_refs)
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
            difficulty=body.difficulty,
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
    q = session.get(Question, question_id)
    if q is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, q.classroom_id, "ASSESSMENT_MANAGE")
    session.rollback()
    q = session.get(Question, question_id)
    if q is None:
        fail(404, "NOT_FOUND")
    if q.type != body.type:
        fail(422, "QUESTION_TYPE_IMMUTABLE")
    await _validate_document_sources(request, q.classroom_id, body.source_refs)
    q = session.scalar(select(Question).where(Question.id == question_id).with_for_update())
    if q is None:
        fail(404, "NOT_FOUND")
    if q.type != body.type:
        fail(409, "QUESTION_TYPE_CHANGED")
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
            difficulty=body.difficulty,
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


@router.get("/questions/{question_id}/versions")
async def list_question_versions(
    question_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    question = session.get(Question, question_id)
    if question is None or question.status == "ARCHIVED":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, question.classroom_id, "ASSESSMENT_MANAGE")
    versions = session.scalars(
        select(QuestionVersion)
        .where(QuestionVersion.question_id == question_id)
        .order_by(QuestionVersion.version_number.desc())
    ).all()
    return {"items": [question_data(question, version, reveal=True) for version in versions]}


@router.get("/classrooms/{classroom_id}/assessments")
async def list_classroom_assessments(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    rows = session.execute(
        select(Assessment, AssessmentVersion)
        .join(AssessmentVersion, AssessmentVersion.id == Assessment.current_version_id)
        .where(Assessment.classroom_id == classroom_id, Assessment.status != "ARCHIVED")
        .order_by(Assessment.created_at.desc())
    ).all()
    items = []
    for assessment, version in rows:
        contents = _item_rows(session, version.id)
        items.append({
            "id": str(assessment.id),
            "classroom_id": str(classroom_id),
            "type": assessment.type,
            "title": assessment.title,
            "status": _assessment_status(assessment, version),
            "version_id": str(version.id),
            "version": version.version_number,
            "revision": version.revision,
            "policy": _public_policy(version.policy),
            "question_count": len(contents),
            "total_points": str(sum((item.max_score for item, _, _ in contents), Decimal(0))),
            "created_at": assessment.created_at,
            "published_at": version.published_at,
        })
    return {"items": items}


def _public_policy(policy: dict[str, Any]) -> dict[str, Any]:
    allowed = {"attempt_scoring", "shuffle_questions", "shuffle_options", "answer_visibility", "assessment_code", "opens_at", "closes_at", "duration_minutes", "max_attempts", "results_at"}
    return {key: value for key, value in policy.items() if key in allowed}


def _assessment_status(assessment: Assessment, version: AssessmentVersion | None) -> str:
    if assessment.status == "PUBLISHED":
        return "PUBLISHED"
    if version and version.policy.get("submitted_for_approval") is True:
        return "PENDING_APPROVAL"
    return assessment.status


def _effective_deadline(assignment: Assignment | None, attempt: Attempt) -> datetime | None:
    deadlines = [_utc_datetime(attempt.expires_at)] if attempt.expires_at else []
    if assignment and assignment.due_at and not assignment.allow_late_submission:
        deadlines.append(_utc_datetime(assignment.due_at))
    return min(deadlines) if deadlines else None


@router.get("/assessments/{assessment_id}")
async def get_assessment(
    assessment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assessment = session.get(Assessment, assessment_id)
    if assessment is None or assessment.status == "ARCHIVED":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    versions = session.scalars(
        select(AssessmentVersion)
        .where(AssessmentVersion.assessment_id == assessment.id)
        .order_by(AssessmentVersion.version_number.desc())
    ).all()
    history = []
    for version in versions:
        items = []
        for item, question_version, question in _item_rows(session, version.id):
            items.append({
                "id": str(item.id),
                "position": item.position,
                "max_score": str(item.max_score),
                "question": question_data(question, question_version, reveal=True),
                "reviewed": str(question.id) in set(version.policy.get("reviewed_question_ids", [])),
            })
        history.append({
            "version_id": str(version.id),
            "version": version.version_number,
            "revision": version.revision,
            "policy": _public_policy(version.policy),
            "published_at": version.published_at,
            "approved_by": str(version.approved_by) if version.approved_by else None,
            "rejection_reason": version.policy.get("rejection_reason") if assessment.status == "DRAFT" else None,
            "items": items,
        })
    current = next((item for item in history if item["version_id"] == str(assessment.current_version_id)), None)
    return {
        "id": str(assessment.id), "classroom_id": str(assessment.classroom_id),
        "creator_id": str(assessment.creator_id), "type": assessment.type, "title": assessment.title,
        "status": _assessment_status(assessment, session.get(AssessmentVersion, assessment.current_version_id) if assessment.current_version_id else None),
        "current_version_id": str(assessment.current_version_id) if assessment.current_version_id else None,
        "versions": history, "current": current,
    }


@router.post("/classrooms/{classroom_id}/assessments/drafts", status_code=201)
async def create_assessment_draft(
    classroom_id: UUID, body: AssessmentDraftCreate, request: Request,
    user: CorePrincipal = User, session: Session = DB,
):
    await authorize(request, user, session, classroom_id, "ASSESSMENT_MANAGE")
    with transaction(session):
        assessment = Assessment(classroom_id=classroom_id, creator_id=user.sub, type="ASSESSMENT", title=body.title.strip(), status="DRAFT")
        if not assessment.title:
            fail(422, "VALIDATION_ERROR")
        session.add(assessment)
        session.flush()
        version = AssessmentVersion(assessment_id=assessment.id, version_number=1, revision=1, policy={"reviewed_question_ids": [], "submitted_for_approval": False})
        session.add(version)
        session.flush()
        assessment.current_version_id = version.id
    return {"id": str(assessment.id), "version_id": str(version.id), "version": version.version_number, "revision": version.revision, "status": "DRAFT"}


@router.put("/assessments/{assessment_id}/draft")
async def save_assessment_draft(
    assessment_id: UUID, body: AssessmentDraftSave, request: Request,
    user: CorePrincipal = User, session: Session = DB,
):
    assessment = session.get(Assessment, assessment_id)
    if assessment is None or assessment.status != "DRAFT":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    session.rollback()
    assessment = session.get(Assessment, assessment_id)
    version = session.get(AssessmentVersion, assessment.current_version_id) if assessment and assessment.current_version_id else None
    if assessment is None or assessment.status != "DRAFT" or version is None or version.published_at is not None or version.policy.get("submitted_for_approval"):
        fail(409, "ASSESSMENT_DRAFT_LOCKED")
    if body.expected_revision != version.revision:
        fail(409, "REVISION_CONFLICT")
    if body.settings.opens_at and body.settings.closes_at and body.settings.closes_at <= body.settings.opens_at:
        fail(422, "ASSESSMENT_WINDOW_INVALID")
    if assessment.type == "ASSESSMENT" and body.settings.grading_policy is None:
        fail(422, "ATTEMPT_SCORING_POLICY_REQUIRED")
    ids = [item.id for item in body.questions]
    if len(set(ids)) != len(ids):
        fail(422, "DUPLICATE_QUESTION")
    classroom_id = assessment.classroom_id
    reviewed: list[str] = []
    question_versions: list[tuple[Question, QuestionVersion, Decimal]] = []
    try:
        session.rollback()
        for item in body.questions:
            await _validate_document_sources(request, classroom_id, item.source_refs)
        with transaction(session):
            assessment = session.scalar(
                select(Assessment).where(Assessment.id == assessment_id).with_for_update()
            )
            version = (
                session.scalar(
                    select(AssessmentVersion)
                    .where(AssessmentVersion.id == assessment.current_version_id)
                    .with_for_update()
                )
                if assessment and assessment.current_version_id
                else None
            )
            if (
                assessment is None
                or assessment.status != "DRAFT"
                or version is None
                or version.published_at is not None
                or version.policy.get("submitted_for_approval")
            ):
                fail(409, "ASSESSMENT_DRAFT_LOCKED")
            if version.revision != body.expected_revision:
                fail(409, "REVISION_CONFLICT")
            previous_reviewed = set(version.policy.get("reviewed_question_ids", []))
            for item in body.questions:
                question = session.scalar(select(Question).where(Question.id == item.id).with_for_update())
                if question is None:
                    question = Question(id=item.id, classroom_id=assessment.classroom_id, author_id=user.sub, type=item.type, status="DRAFT" if item.ai_proposed else "ACTIVE")
                    session.add(question)
                    session.flush()
                    latest = None
                else:
                    if question.classroom_id != assessment.classroom_id or question.status == "ARCHIVED":
                        fail(404, "NOT_FOUND")
                    if question.type != item.type:
                        fail(422, "QUESTION_TYPE_IMMUTABLE")
                    latest = session.scalar(select(QuestionVersion).where(QuestionVersion.question_id == question.id).order_by(QuestionVersion.version_number.desc()).limit(1))
                if latest is not None and _same_question_version(latest, item):
                    question_version = latest
                    if str(question.id) in previous_reviewed:
                        reviewed.append(str(question.id))
                else:
                    question_version = QuestionVersion(
                        question_id=question.id, version_number=(latest.version_number + 1 if latest else 1),
                        content=item.content, answer_key=item.answer_key, rubric=item.rubric,
                        source_refs=item.source_refs, max_score=item.max_score,
                        difficulty=item.difficulty,
                    )
                    session.add(question_version)
                    session.flush()
                    question.current_version_id = question_version.id
                    question.status = "DRAFT" if item.ai_proposed else "ACTIVE"
                question_versions.append((question, question_version, item.max_score))
            session.execute(delete(AssessmentItem).where(AssessmentItem.assessment_version_id == version.id))
            for position, (question, question_version, max_score) in enumerate(question_versions):
                session.add(AssessmentItem(assessment_version_id=version.id, question_version_id=question_version.id, position=position, max_score=max_score))
            assessment.title = body.settings.title.strip()
            version.policy = _assessment_policy(body.settings, version.policy, reviewed)
            version.revision += 1
    except HTTPException:  # noqa: TRY203 - preserve API exception flow across transaction.
        raise
    return await get_assessment(assessment_id, request, user, session)


@router.post("/assessments/{assessment_id}/questions/{question_id}/review")
async def review_assessment_question(
    assessment_id: UUID, question_id: UUID, body: RevisionInput,
    request: Request, user: CorePrincipal = User, session: Session = DB,
):
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    if assessment is None or assessment.status != "DRAFT" or assessment.current_version_id is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    version = session.scalar(select(AssessmentVersion).where(AssessmentVersion.id == assessment.current_version_id).with_for_update()) if assessment and assessment.current_version_id else None
    if assessment is None or assessment.status != "DRAFT" or version is None:
        fail(404, "NOT_FOUND")
    item = session.scalar(select(AssessmentItem).join(QuestionVersion, QuestionVersion.id == AssessmentItem.question_version_id).where(AssessmentItem.assessment_version_id == version.id, QuestionVersion.question_id == question_id).limit(1))
    if item is None:
        fail(404, "NOT_FOUND")
    if version.revision != body.expected_revision:
        fail(409, "REVISION_CONFLICT")
    with transaction(session):
        question = session.scalar(select(Question).where(Question.id == question_id).with_for_update())
        if question is None or question.classroom_id != assessment.classroom_id:
            fail(404, "NOT_FOUND")
        question.status = "ACTIVE"
        policy = dict(version.policy)
        reviewed = set(policy.get("reviewed_question_ids", []))
        reviewed.add(str(question_id))
        policy["reviewed_question_ids"] = sorted(reviewed)
        version.policy = policy
        version.revision += 1
    return await get_assessment(assessment_id, request, user, session)


@router.post("/assessments/{assessment_id}/submit-for-approval")
async def submit_assessment_for_approval(
    assessment_id: UUID, body: RevisionInput, request: Request,
    user: CorePrincipal = User, session: Session = DB,
):
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    if assessment is None or assessment.status != "DRAFT" or assessment.current_version_id is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    version = session.scalar(select(AssessmentVersion).where(AssessmentVersion.id == assessment.current_version_id).with_for_update()) if assessment and assessment.current_version_id else None
    if assessment is None or assessment.status != "DRAFT" or version is None:
        fail(404, "NOT_FOUND")
    if version is None or version.revision != body.expected_revision:
        fail(409, "REVISION_CONFLICT")
    if not session.scalar(select(AssessmentItem.id).where(AssessmentItem.assessment_version_id == version.id).limit(1)):
        fail(422, "ASSESSMENT_EMPTY")
    drafts = session.scalar(select(Question.id).join(QuestionVersion, QuestionVersion.question_id == Question.id).join(AssessmentItem, AssessmentItem.question_version_id == QuestionVersion.id).where(AssessmentItem.assessment_version_id == version.id, Question.status != "ACTIVE").limit(1))
    if drafts is not None:
        fail(409, "ASSESSMENT_QUESTIONS_UNREVIEWED")
    if assessment.type == "ASSESSMENT" and version.policy.get("attempt_scoring") not in {"BEST", "LATEST", "AVERAGE"}:
        fail(422, "ATTEMPT_SCORING_POLICY_REQUIRED")
    with transaction(session):
        policy = dict(version.policy)
        policy["submitted_for_approval"] = True
        policy.pop("rejection_reason", None)
        version.policy = policy
        version.revision += 1
    return await get_assessment(assessment_id, request, user, session)


@router.post("/assessments/{assessment_id}/review")
async def decide_assessment_review(
    assessment_id: UUID, body: AssessmentReviewInput, request: Request,
    user: CorePrincipal = User, session: Session = DB,
):
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    if assessment is None or assessment.status != "DRAFT" or assessment.current_version_id is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_APPROVE")
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    version = session.scalar(select(AssessmentVersion).where(AssessmentVersion.id == assessment.current_version_id).with_for_update()) if assessment and assessment.current_version_id else None
    if assessment is None or assessment.status != "DRAFT" or version is None:
        fail(404, "NOT_FOUND")
    if version is None or version.revision != body.expected_revision or version.policy.get("submitted_for_approval") is not True:
        fail(409, "REVISION_CONFLICT")
    with transaction(session):
        policy = dict(version.policy)
        policy["submitted_for_approval"] = False
        if body.decision == "REJECT":
            policy["rejection_reason"] = body.reason
        else:
            if not session.scalar(select(AssessmentItem.id).where(AssessmentItem.assessment_version_id == version.id).limit(1)):
                fail(422, "ASSESSMENT_EMPTY")
            version.published_at = datetime.now(UTC)
            version.approved_by = user.sub
            assessment.status = "PUBLISHED"
            policy.pop("rejection_reason", None)
        version.policy = policy
        version.revision += 1
    return await get_assessment(assessment_id, request, user, session)


@router.post("/assessments/{assessment_id}/versions")
async def create_assessment_version(
    assessment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    if assessment is None or assessment.status != "PUBLISHED" or assessment.current_version_id is None:
        fail(409, "ASSESSMENT_NOT_PUBLISHED")
    await authorize(request, user, session, assessment.classroom_id, "ASSESSMENT_MANAGE")
    assessment = session.scalar(select(Assessment).where(Assessment.id == assessment_id).with_for_update())
    if assessment is None or assessment.status != "PUBLISHED" or assessment.current_version_id is None:
        fail(409, "ASSESSMENT_NOT_PUBLISHED")
    current = session.get(AssessmentVersion, assessment.current_version_id)
    if current is None:
        fail(404, "NOT_FOUND")
    policy = dict(current.policy)
    policy["reviewed_question_ids"] = []
    policy["submitted_for_approval"] = False
    policy.pop("rejection_reason", None)
    with transaction(session):
        version = AssessmentVersion(assessment_id=assessment.id, version_number=current.version_number + 1, revision=1, policy=policy)
        session.add(version)
        session.flush()
        for item, _question_version, _question in _item_rows(session, current.id):
            session.add(AssessmentItem(assessment_version_id=version.id, question_version_id=item.question_version_id, position=item.position, max_score=item.max_score))
        assessment.current_version_id = version.id
        assessment.status = "DRAFT"
    return await get_assessment(assessment_id, request, user, session)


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
    if session.scalar(
        select(Question.id)
        .join(QuestionVersion, QuestionVersion.question_id == Question.id)
        .join(AssessmentItem, AssessmentItem.question_version_id == QuestionVersion.id)
        .where(AssessmentItem.assessment_version_id == version.id, Question.status != "ACTIVE")
        .limit(1)
    ) is not None:
        fail(409, "ASSESSMENT_QUESTIONS_UNREVIEWED")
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


@router.post("/classrooms/{classroom_id}/assignments/publish", status_code=201)
async def create_and_publish_assignment(
    classroom_id: UUID,
    body: AssignmentPublishInput,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    if not idempotency_key or len(idempotency_key) > 160:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    await authorize(request, user, session, classroom_id, "ASSIGNMENT_CREATE")
    existing = session.scalar(select(Assignment).where(Assignment.idempotency_key == idempotency_key))
    if existing is not None:
        existing_version = session.get(AssessmentVersion, existing.assessment_version_id)
        existing_assessment = session.get(Assessment, existing_version.assessment_id) if existing_version else None
        same_request = (
            existing.classroom_id == classroom_id
            and existing_assessment is not None
            and existing_assessment.id == body.assessment_id
            and _utc_datetime(existing.opens_at) == _utc_datetime(body.opens_at)
            and _utc_datetime(existing.due_at) == _utc_datetime(body.due_at)
            and existing.time_limit_seconds == body.time_limit_seconds
            and existing.max_attempts == body.max_attempts
            and existing.allow_late_submission == body.allow_late_submission
        )
        if not same_request:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return {**assignment_read(existing, session), "status": existing.status}
    assessment = session.scalar(select(Assessment).where(Assessment.id == body.assessment_id).with_for_update())
    if assessment is None or assessment.classroom_id != classroom_id or assessment.status != "PUBLISHED" or assessment.type not in {"ASSESSMENT", "ASSIGNMENT"}:
        fail(404, "PUBLISHED_ASSESSMENT_NOT_FOUND")
    version_id = assessment.current_version_id
    if version_id is None:
        fail(409, "ASSESSMENT_VERSION_MISSING")
    with transaction(session):
        assignment = Assignment(
            assessment_version_id=version_id,
            idempotency_key=idempotency_key,
            classroom_id=classroom_id,
            opens_at=body.opens_at,
            due_at=body.due_at,
            time_limit_seconds=body.time_limit_seconds,
            max_attempts=body.max_attempts,
            allow_late_submission=body.allow_late_submission,
            status="PUBLISHED",
        )
        session.add(assignment)
        session.flush()
        session.add(OutboxEvent(
            event_id=uuid4(),
            event_type="learning.assignment_published",
            payload={"assignment_id": str(assignment.id), "classroom_id": str(classroom_id)},
        ))
    return {**assignment_read(assignment, session), "status": assignment.status}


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


def assignment_read(assignment: Assignment, session: Session) -> dict[str, Any]:
    version = session.get(AssessmentVersion, assignment.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id) if version else None
    items = _item_rows(session, version.id) if version else []
    return {
        "id": str(assignment.id),
        "classroom_id": str(assignment.classroom_id),
        "assessment_version_id": str(assignment.assessment_version_id),
        "assessment_id": str(assessment.id) if assessment else None,
        "title": assessment.title if assessment else "",
        "assessment_type": assessment.type if assessment else "",
        "assessment_code": version.policy.get("assessment_code") if version else None,
        "assessment_version_number": version.version_number if version else None,
        "question_count": len(items),
        "total_points": str(sum((item.max_score for item, _, _ in items), Decimal(0))),
        "policy": _public_policy(version.policy) if version else {},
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
    return {"server_now": datetime.now(UTC), "items": [assignment_read(assignment, session) for assignment in rows]}


@router.get("/classrooms/{classroom_id}/active-assessment-attempts/mine")
async def own_active_assessment_attempts(
    classroom_id: UUID,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "ASSIGNMENT_SUBMIT")
    now = datetime.now(UTC)
    rows = session.execute(
        select(Attempt, Assessment, Assignment)
        .join(Assignment, Attempt.assignment_id == Assignment.id)
        .join(AssessmentVersion, Assignment.assessment_version_id == AssessmentVersion.id)
        .join(Assessment, AssessmentVersion.assessment_id == Assessment.id)
        .where(
            Attempt.user_id == user.sub,
            Assignment.classroom_id == classroom_id,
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
        .order_by(Attempt.started_at.desc(), Attempt.id.desc())
        .limit(20)
    ).all()
    return {
        "classroom_id": str(classroom_id),
        "user_id": str(user.sub),
        "server_now": now,
        "items": [
            {
                "attempt_id": str(attempt.id),
                "assignment_id": str(assignment.id),
                "assessment_id": str(assessment.id),
                "assessment_title": assessment.title,
                "started_at": attempt.started_at,
                "expires_at": attempt.expires_at,
                "effective_deadline": _effective_deadline(assignment, attempt),
            }
            for attempt, assessment, assignment in rows
        ],
    }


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
    return assignment_read(assignment, session)


@router.get("/assignments/{assignment_id}/attempts/mine")
async def own_assignment_attempts(
    assignment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
    assignment = session.get(Assignment, assignment_id)
    if assignment is None or assignment.status not in {"PUBLISHED", "CLOSED"}:
        fail(404, "NOT_FOUND")
    attempts = session.scalars(
        select(Attempt)
        .where(Attempt.assignment_id == assignment.id, Attempt.user_id == user.sub)
        .order_by(Attempt.started_at.desc(), Attempt.id.desc())
    ).all()
    active = [attempt for attempt in attempts if attempt.status == "IN_PROGRESS"]
    return {
        "assignment_id": str(assignment.id),
        "server_now": datetime.now(UTC),
        "attempts_remaining": max(0, assignment.max_attempts - len(attempts)),
        "active_attempt_ids": [str(attempt.id) for attempt in active],
        "items": [
            {"id": str(attempt.id), "status": attempt.status, "started_at": attempt.started_at,
             "expires_at": attempt.expires_at, "effective_deadline": _effective_deadline(assignment, attempt),
             "submitted_at": attempt.submitted_at}
            for attempt in attempts
        ],
    }


@router.get("/assignments/{assignment_id}/submissions")
async def assignment_submissions(
    assignment_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "GRADE_MANAGE")
    assignment = session.get(Assignment, assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    attempts = session.scalars(
        select(Attempt)
        .where(Attempt.assignment_id == assignment.id)
        .order_by(Attempt.started_at, Attempt.id)
    ).all()
    rows = []
    attempt_numbers: dict[UUID, int] = {}
    for attempt in attempts:
        attempt_numbers[attempt.user_id] = attempt_numbers.get(attempt.user_id, 0) + 1
        if attempt.status not in {"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}:
            continue
        grades = session.scalars(select(Grade).where(Grade.attempt_id == attempt.id)).all()
        rows.append({
            "id": str(attempt.id), "assignment_id": str(assignment.id),
            "student_id": str(attempt.user_id), "status": attempt.status,
            "attempt_number": attempt_numbers[attempt.user_id],
            "started_at": attempt.started_at, "submitted_at": attempt.submitted_at,
            "late": bool(assignment.due_at and attempt.submitted_at and attempt.submitted_at > assignment.due_at),
            "assessment_type": (session.get(Assessment, session.get(AssessmentVersion, assignment.assessment_version_id).assessment_id).type),
            "published": attempt.status == "PUBLISHED",
            "graded_item_count": len(grades),
            "total_item_count": len(_item_rows(session, attempt.assessment_version_id)),
            "score_10": _score_ten(session, attempt) if attempt.status == "PUBLISHED" else None,
        })
    rows.sort(key=lambda item: item["submitted_at"] or item["started_at"], reverse=True)
    return {"items": rows}


@router.get("/attempts/{attempt_id}/grading")
async def attempt_grading_detail(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = session.get(Attempt, attempt_id)
    if attempt is None or attempt.assignment_id is None:
        fail(404, "NOT_FOUND")
    assignment = session.get(Assignment, attempt.assignment_id)
    if assignment is None:
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assignment.classroom_id, "GRADE_MANAGE")
    if attempt.status not in {"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}:
        fail(409, "ATTEMPT_NOT_SUBMITTED")
    answers = {answer.assessment_item_id: answer for answer in session.scalars(select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)).all()}
    grades = {grade.assessment_item_id: grade for grade in session.scalars(select(Grade).where(Grade.attempt_id == attempt.id)).all()}
    items = []
    all_changes = []
    for item, version, question in _item_rows(session, attempt.assessment_version_id):
        grade = grades.get(item.id)
        history = session.scalars(select(GradeHistory).where(GradeHistory.grade_id == grade.id).order_by(GradeHistory.changed_at, GradeHistory.id)).all() if grade else []
        all_changes.extend(
            {
                "reason": entry.reason,
                "changed_by": str(entry.changed_by),
                "changed_at": entry.changed_at,
            }
            for entry in history
        )
        items.append({
            "item_id": str(item.id), "type": question.type,
            "question": question_data(question, version, reveal=True),
            "answer": answers[item.id].answer if item.id in answers else None,
            "answer_revision": answers[item.id].revision if item.id in answers else None,
            "max_score": str(item.max_score),
            "grade": ({"id": str(grade.id), "score": str(grade.score), "feedback": grade.feedback, "graded_by": str(grade.graded_by) if grade.graded_by else None, "confirmed_at": grade.confirmed_at, "published_at": grade.published_at, "history": [{"old_score": str(entry.old_score) if entry.old_score is not None else None, "new_score": str(entry.new_score), "reason": entry.reason, "changed_by": str(entry.changed_by), "changed_at": entry.changed_at} for entry in history]} if grade else None),
        })
    assessment = session.get(Assessment, session.get(AssessmentVersion, attempt.assessment_version_id).assessment_id)
    revision = grade_version(session, attempt.id)
    latest_change = max(all_changes, key=lambda entry: entry["changed_at"], default=None)
    pending = None
    if grades and attempt.status != "PUBLISHED":
        pending = {
            "id": str(attempt.id), "base_version": revision,
            "scores": {str(item_id): float(grade.score) for item_id, grade in grades.items()},
            "feedback": "\n".join(dict.fromkeys(grade.feedback for grade in grades.values() if grade.feedback)),
            "reason": latest_change["reason"] if latest_change else "",
            "proposed_by": str(latest_change["changed_by"]) if latest_change else "",
        }
    can_approve = assessment.type != "ASSESSMENT"
    if assessment.type == "ASSESSMENT":
        try:
            await authorize(request, user, session, assignment.classroom_id, "ASSESSMENT_APPROVE")
            can_approve = True
        except HTTPException as error:
            if error.status_code != 403:
                raise
    effective = None
    if attempt.status == "PUBLISHED":
        total_score = _score_ten(session, attempt)
        effective = {"version": revision, "score": str(total_score) if total_score is not None else "0", "feedback": "\n".join(dict.fromkeys(grade.feedback for grade in grades.values() if grade.feedback)), "reason": latest_change["reason"] if latest_change else "", "at": latest_change["changed_at"] if latest_change else attempt.submitted_at, "approved_by": None}
    return {"attempt_id": str(attempt.id), "assignment_id": str(assignment.id), "classroom_id": str(assignment.classroom_id), "student_id": str(attempt.user_id), "status": attempt.status, "assessment_title": assessment.title, "assessment_version_number": session.get(AssessmentVersion, attempt.assessment_version_id).version_number, "started_at": attempt.started_at, "submitted_at": attempt.submitted_at, "grade_version": revision, "pending_proposal": pending, "effective_grade": effective, "can_approve": can_approve, "items": items}


@router.get("/attempts/{attempt_id}/grade-history")
async def attempt_grade_history(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = session.get(Attempt, attempt_id)
    if attempt is None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id) if version else None
    if assessment is None:
        fail(404, "NOT_FOUND")
    if attempt.assignment_id is not None and "LECTURER" in user.roles:
        await authorize(request, user, session, assessment.classroom_id, "GRADE_MANAGE")
    elif attempt.user_id == user.sub and attempt.status == "PUBLISHED":
        await authorize(request, user, session, assessment.classroom_id, "ASSIGNMENT_SUBMIT" if attempt.assignment_id else "PRACTICE_ACCESS")
    else:
        fail(403, "FORBIDDEN")
    grades = session.scalars(select(Grade).where(Grade.attempt_id == attempt.id)).all()
    history = []
    for grade in grades:
        changes = session.scalars(select(GradeHistory).where(GradeHistory.grade_id == grade.id).order_by(GradeHistory.changed_at, GradeHistory.id)).all()
        history.append({
            "item_id": str(grade.assessment_item_id), "current_score": str(grade.score),
            "feedback": grade.feedback, "published_at": grade.published_at,
            "history": [{"old_score": str(item.old_score) if item.old_score is not None else None, "new_score": str(item.new_score), "reason": item.reason, "changed_by": str(item.changed_by), "changed_at": item.changed_at} for item in changes],
        })
    return {"attempt_id": str(attempt.id), "status": attempt.status, "items": history}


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
    if assignment.opens_at and now < _utc_datetime(assignment.opens_at):
        fail(409, "NOT_OPEN")
    if assignment.due_at and now > _utc_datetime(assignment.due_at):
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
        "classroom_id": str(assignment.classroom_id),
        "assignment_id": str(assignment.id),
        "assessment_id": str(version.assessment_id),
        "assessment_title": session.get(Assessment, version.assessment_id).title,
        "assessment_code": version.policy.get("assessment_code"),
        "assessment_version_id": str(version.id),
        "assessment_version_number": version.version_number,
        "attempt_number": count + 1,
        "server_now": now,
        "effective_deadline": _effective_deadline(assignment, attempt),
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
        str(answer.assessment_item_id): {"answer": answer.answer, "revision": answer.revision, "saved_at": answer.saved_at}
        for answer in session.scalars(
            select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
        )
    }
    by_id = {
        str(item.id): (item, version, question)
        for item, version, question in _item_rows(session, attempt.assessment_version_id)
    }
    ordered_ids = attempt.question_order or list(by_id)
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id)
    assignment = session.get(Assignment, attempt.assignment_id) if attempt.assignment_id else None
    return {
        "id": str(attempt.id),
        "status": attempt.status,
        "classroom_id": str(assessment.classroom_id),
        "assignment_id": str(assignment.id) if assignment else None,
        "assessment_id": str(assessment.id),
        "assessment_title": assessment.title,
        "assessment_code": version.policy.get("assessment_code"),
        "assessment_version_id": str(version.id),
        "assessment_version_number": version.version_number,
        "attempt_number": len(session.scalars(select(Attempt.id).where(Attempt.user_id == user.sub, Attempt.assignment_id == attempt.assignment_id)).all()) if attempt.assignment_id else 1,
        "server_now": datetime.now(UTC),
        "effective_deadline": _effective_deadline(assignment, attempt),
        "started_at": attempt.started_at,
        "expires_at": attempt.expires_at,
        "submitted_at": attempt.submitted_at,
        "answers": saved,
        "receipt": submission_read(session, attempt) if attempt.status != "IN_PROGRESS" else None,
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
    if attempt.expires_at and now >= _utc_datetime(attempt.expires_at):
        await _submit_expired(session, attempt, assignment)
        fail(409, "ATTEMPT_EXPIRED")
    if (
        assignment
        and assignment.due_at
        and now > _utc_datetime(assignment.due_at)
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
        response_valid, response_complete = _practice_response_state(question, qv, body.answer)
        if response_valid and response_complete:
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


def _practice_response_state(
    question: Question, question_version: QuestionVersion, answer: Any
) -> tuple[bool, bool]:
    """Return structural validity and completeness separately from grading correctness."""
    if not isinstance(answer, dict):
        return False, False
    if question.type == "SINGLE_CHOICE":
        options = question_version.content.get("options")
        if not isinstance(options, list):
            return False, False
        option_ids = {
            option.get("id")
            for option in options
            if isinstance(option, dict) and isinstance(option.get("id"), str)
        }
        valid = isinstance(answer.get("value"), str) and answer["value"] in option_ids
        return valid, valid
    if question.type == "MULTIPLE_CHOICE":
        options = question_version.content.get("options")
        if not isinstance(options, list):
            return False, False
        option_ids = {
            option.get("id")
            for option in options
            if isinstance(option, dict) and isinstance(option.get("id"), str)
        }
        selected = answer.get("selected_options")
        valid = (
            isinstance(selected, list)
            and all(isinstance(option_id, str) and option_id in option_ids for option_id in selected)
        )
        # The current practice answer schema treats at least one selected option as a complete response.
        return valid, valid and bool(selected)
    if question.type == "TRUE_FALSE":
        statements = question_version.content.get("statements", [])
        if not isinstance(statements, list):
            return False, False
        statement_ids = {
            statement.get("id")
            for statement in statements
            if isinstance(statement, dict) and isinstance(statement.get("id"), str)
        }
        values = answer.get("value")
        valid = (
            isinstance(values, dict)
            and all(
                statement_id in statement_ids and type(value) is bool
                for statement_id, value in values.items()
            )
        )
        # A dict is the persisted TRUE_FALSE response representation, so duplicate IDs cannot occur.
        complete = valid and bool(statement_ids) and values.keys() == statement_ids
        return valid, complete
    # SHORT_ESSAY has no answer key and is excluded from the Practice catalog/instant feedback.
    return False, False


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
    # The production session disables autoflush, so pending objective grades must be
    # persisted to the session before counting them to decide whether grading is complete.
    session.flush()
    count = len(_item_rows(session, attempt.assessment_version_id))
    graded = len(session.scalars(select(Grade.id).where(Grade.attempt_id == attempt.id)).all())
    attempt.status = "GRADED" if count == graded else "GRADING"


def _submit_expired(session: Session, attempt: Attempt, assignment: Assignment | None):
    with transaction(session):
        attempt.status = "SUBMITTED"
        attempt.submitted_at = datetime.now(UTC)
        attempt.submission_reason = "TIMEOUT"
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
        return submission_read(session, attempt)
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
    timed_out = bool(attempt.expires_at and now > _utc_datetime(attempt.expires_at))
    if timed_out:
        now = attempt.expires_at
    if (
        assignment
        and assignment.due_at
        and now > _utc_datetime(assignment.due_at)
        and not assignment.allow_late_submission
    ):
        fail(409, "DEADLINE_PASSED")
    with transaction(session):
        attempt.status = "SUBMITTED"
        attempt.submitted_at = now
        attempt.submission_reason = "TIMEOUT" if timed_out else "MANUAL"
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
    return submission_read(session, attempt)


def submission_read(session: Session, attempt: Attempt) -> dict[str, Any]:
    answers = session.scalars(select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)).all()
    return {
        "id": str(attempt.id),
        "status": attempt.status,
        "submitted_at": attempt.submitted_at,
        "saved_answer_count": len(answers),
        "total_question_count": len(_item_rows(session, attempt.assessment_version_id)),
        "saved_revision": sum(answer.revision for answer in answers),
        "result_released": attempt.status == "PUBLISHED",
        "reason": attempt.submission_reason,
    }


def grade_version(session: Session, attempt_id: UUID) -> int:
    return int(session.scalar(
        select(func.count()).select_from(GradeHistory).join(Grade, Grade.id == GradeHistory.grade_id).where(Grade.attempt_id == attempt_id)
    ) or 0)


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
    if body.expected_grade_version is not None and body.expected_grade_version != grade_version(session, attempt.id):
        fail(409, "GRADE_VERSION_CONFLICT")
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
                    feedback=body.feedback,
                    graded_by=user.sub,
                    confirmed_at=now,
                )
                session.add(grade)
                session.flush()
            else:
                grade.score = score
                if body.feedback is not None:
                    grade.feedback = body.feedback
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
    assessment = session.get(Assessment, version.assessment_id) if version else None
    if attempt.assignment_id:
        assignment = session.get(Assignment, attempt.assignment_id)
        if owner:
            await authorize(request, user, session, assignment.classroom_id, "ASSIGNMENT_SUBMIT")
        elif "LECTURER" in user.roles:
            await authorize(request, user, session, assignment.classroom_id, "GRADE_MANAGE")
        else:
            fail(403, "FORBIDDEN")
    else:
        if not owner or assessment is None:
            fail(403, "FORBIDDEN")
        await authorize(request, user, session, assessment.classroom_id, "PRACTICE_ACCESS")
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
    published = attempt.status == "PUBLISHED"
    answers = {answer.assessment_item_id: answer for answer in session.scalars(select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)).all()}
    grades_by_item = {grade.assessment_item_id: grade for grade in grades}
    can_reveal = published and version.policy.get("answer_visibility") == "AFTER_PUBLICATION"
    questions = []
    for item, question_version, question in _item_rows(session, attempt.assessment_version_id):
        grade = grades_by_item.get(item.id)
        history = session.scalars(select(GradeHistory).where(GradeHistory.grade_id == grade.id).order_by(GradeHistory.changed_at, GradeHistory.id)).all() if grade else []
        questions.append({
            "item_id": str(item.id), "question": question_data(question, question_version, reveal=can_reveal),
            "answer": answers[item.id].answer if item.id in answers else None,
            "score": str(grade.score) if grade else None, "max_score": str(item.max_score),
            "feedback": grade.feedback if grade else None,
            "released_solution": question_version.content.get("explanation") if can_reveal else None,
            "source": None,
            "grade_history": [{"old_score": str(entry.old_score) if entry.old_score is not None else None, "new_score": str(entry.new_score), "reason": entry.reason, "changed_at": entry.changed_at, "changed_by": str(entry.changed_by)} for entry in history],
        })
    grade_history = [entry for item in questions for entry in item["grade_history"]]
    latest_history = max(grade_history, key=lambda entry: entry["changed_at"], default=None)
    effective_at = (
        latest_history["changed_at"]
        if latest_history
        else max((grade.published_at for grade in grades if grade.published_at), default=attempt.submitted_at)
    )
    return {
        "attempt_id": str(attempt.id),
        "classroom_id": str(assessment.classroom_id),
        "assessment_id": str(assessment.id),
        "assessment_title": assessment.title,
        "assessment_version_number": version.version_number,
        "status": attempt.status,
        "released": published,
        "receipt": submission_read(session, attempt),
        "grade_version": grade_version(session, attempt.id),
        "grades": [
            {"item_id": str(g.assessment_item_id), "score": str(g.score), "feedback": g.feedback}
            for g in grades
        ],
        "score_10": score,
        "selected_score_10": selected_score,
        "effective_grade": ({"version": grade_version(session, attempt.id), "score": str(selected_score) if selected_score is not None else None, "feedback": "\n".join(dict.fromkeys(g.feedback for g in grades if g.feedback)), "reason": latest_history["reason"] if latest_history else "", "at": effective_at, "approved_by": None} if published and selected_score is not None else None),
        "questions": questions,
        "grade_history": grade_history,
        "appeal": {"allowed": False, "reason": "APPEAL_API_UNAVAILABLE", "status": "NONE", "submitted_reason": None},
        "pending_grade_proposal": False,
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
    if attempt.status == "GRADING":
        total = len(_item_rows(session, attempt.assessment_version_id))
        graded = int(
            session.scalar(
                select(func.count(Grade.id)).where(Grade.attempt_id == attempt.id)
            )
            or 0
        )
        if total > 0 and graded == total:
            attempt.status = "GRADED"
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
    if body.expected_grade_version is not None and body.expected_grade_version != grade_version(session, attempt.id):
        fail(409, "GRADE_VERSION_CONFLICT")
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
        if body.feedback is not None:
            grade.feedback = body.feedback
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
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    if body.type != "PRACTICE":
        fail(422, "PRACTICE_TYPE_REQUIRED")
    await authorize(request, user, session, classroom_id, "PRACTICE_ACCESS")
    if not idempotency_key or len(idempotency_key) > 160:
        fail(400, "IDEMPOTENCY_KEY_REQUIRED")
    existing = session.scalar(select(Attempt).where(Attempt.idempotency_key == idempotency_key))
    if existing is not None:
        version = session.get(AssessmentVersion, existing.assessment_version_id)
        assessment = session.get(Assessment, version.assessment_id) if version else None
        if existing.user_id != user.sub or assessment is None or assessment.classroom_id != classroom_id or assessment.type != "PRACTICE":
            fail(409, "IDEMPOTENCY_CONFLICT")
        existing_question_ids = [str(question.id) for _, _, question in _item_rows(session, existing.assessment_version_id)]
        if assessment.title != body.title or existing_question_ids != [str(item_id) for item_id in body.item_ids]:
            fail(409, "IDEMPOTENCY_CONFLICT")
        return {"session_id": str(assessment.id), "attempt_id": str(existing.id), "status": existing.status}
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
            title=body.title,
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
            idempotency_key=idempotency_key,
            status="IN_PROGRESS",
            started_at=datetime.now(UTC),
            expires_at=None,
            question_order=[],
            option_order={},
        )
        session.add(attempt)
        session.flush()
        attempt.question_order = [str(i.id) for i, _, _ in _item_rows(session, version.id)]
    return {"session_id": str(assessment.id), "attempt_id": str(attempt.id), "status": attempt.status, "server_now": datetime.now(UTC)}


@router.get("/classrooms/{classroom_id}/practice-questions")
async def list_practice_questions(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "PRACTICE_ACCESS")
    rows = session.execute(
        select(Question, QuestionVersion)
        .join(QuestionVersion, QuestionVersion.id == Question.current_version_id)
        .where(
            Question.classroom_id == classroom_id,
            Question.status == "ACTIVE",
            Question.type != "SHORT_ESSAY",
        )
        .order_by(Question.created_at.desc())
    ).all()
    items = []
    for question, version in rows:
        item = question_data(question, version, reveal=False)
        item["content"] = _public_content(item["content"])
        items.append(item)
    return {"items": items}


@router.get("/classrooms/{classroom_id}/practice-sessions/history")
async def practice_history(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "PRACTICE_ACCESS")
    rows = session.execute(
        select(Attempt, AssessmentVersion, Assessment)
        .join(AssessmentVersion, AssessmentVersion.id == Attempt.assessment_version_id)
        .join(Assessment, Assessment.id == AssessmentVersion.assessment_id)
        .where(Attempt.user_id == user.sub, Assessment.classroom_id == classroom_id, Assessment.type == "PRACTICE")
        .order_by(Attempt.started_at.desc(), Attempt.id.desc())
    ).all()
    items = []
    practice_number: dict[UUID, int] = {}
    for prior_attempt, _, _ in rows:
        for _, _, question in _item_rows(session, prior_attempt.assessment_version_id):
            practice_number[question.id] = practice_number.get(question.id, 0) + 1
    seen_number: dict[UUID, int] = {}
    for attempt, version, assessment in rows:
        attempt_items = _item_rows(session, version.id)
        question_ids = [str(question.id) for _, _, question in attempt_items]
        numbers = []
        for _, _, question in attempt_items:
            seen_number[question.id] = seen_number.get(question.id, 0) + 1
            numbers.append(practice_number[question.id] - seen_number[question.id] + 1)
        answers = {answer.assessment_item_id: answer for answer in session.scalars(select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)).all()}
        correct = 0
        scored = 0
        for item, question_version, question in attempt_items:
            answer = answers.get(item.id)
            if question.type == "SHORT_ESSAY" or answer is None:
                continue
            scored += 1
            if _grade_objective(question.type, question_version.answer_key, answer.answer, item.max_score) == item.max_score:
                correct += 1
        items.append({
            "attempt_id": str(attempt.id), "practice_id": str(assessment.id),
            "question_ids": question_ids, "title": assessment.title,
            "status": attempt.status, "started_at": attempt.started_at,
            "completed_at": attempt.submitted_at, "attempt_version_id": str(version.id),
            "attempt_version_number": version.version_number,
            "attempt_number": min(numbers) if numbers else 1,
            "answered_count": len(answers), "question_count": len(attempt_items),
            "scored_count": scored, "correct_count": correct,
        })
    return {"classroom_id": str(classroom_id), "server_now": datetime.now(UTC), "items": items}


@router.get("/attempts/{attempt_id}/practice-feedback")
async def practice_feedback(
    attempt_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    attempt = get_attempt(session, attempt_id, user)
    if attempt.assignment_id is not None:
        fail(404, "NOT_FOUND")
    version = session.get(AssessmentVersion, attempt.assessment_version_id)
    assessment = session.get(Assessment, version.assessment_id) if version else None
    if assessment is None or assessment.type != "PRACTICE":
        fail(404, "NOT_FOUND")
    await authorize(request, user, session, assessment.classroom_id, "PRACTICE_ACCESS")
    answers = {answer.assessment_item_id: answer for answer in session.scalars(select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)).all()}
    items = []
    for item, question_version, question in _item_rows(session, attempt.assessment_version_id):
        answer = answers.get(item.id)
        feedback = None
        correct_answer = None
        response_valid, response_complete = _practice_response_state(
            question, question_version, answer.answer
        ) if answer is not None else (False, False)
        if response_valid and response_complete:
            score = _grade_objective(question.type, question_version.answer_key, answer.answer, item.max_score)
            feedback = {"correct": score == item.max_score, "score": str(score), "explanation": question_version.content.get("explanation")}
            correct_answer = question_version.answer_key
        items.append({
            "item_id": str(item.id), "question_id": str(question.id), "type": question.type,
            "content": _public_content(question_version.content),
            "answer": answer.answer if answer is not None else None,
            "revision": answer.revision if answer is not None else None,
            "max_score": str(item.max_score), "feedback": feedback,
            "correct_answer": correct_answer,
        })
    return {
        "attempt_id": str(attempt.id), "practice_id": str(assessment.id),
        "classroom_id": str(assessment.classroom_id), "status": attempt.status,
        "started_at": attempt.started_at, "completed_at": attempt.submitted_at,
        "server_now": datetime.now(UTC), "items": items,
    }


@router.get("/classrooms/{classroom_id}/analytics")
async def classroom_analytics(
    classroom_id: UUID, request: Request, user: CorePrincipal = User, session: Session = DB
):
    await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
    metrics = _assignment_analytics_metrics(session, [classroom_id])
    return {
        **metrics,
        "completion": None,
        "completion_evidence": "ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE",
        "evidence": metrics["evidence_status"],
    }


def _assignment_analytics_metrics(session: Session, classroom_ids: list[UUID]) -> dict[str, Any]:
    if not classroom_ids:
        return {
            "attempts": 0,
            "published_attempts": 0,
            "average_score_10": None,
            "evidence_status": "INSUFFICIENT_DATA",
        }
    rows = session.execute(
        select(Attempt.id, Attempt.status, Grade.score, AssessmentItem.max_score)
        .join(Assignment, Attempt.assignment_id == Assignment.id)
        .outerjoin(Grade, Grade.attempt_id == Attempt.id)
        .outerjoin(AssessmentItem, Grade.assessment_item_id == AssessmentItem.id)
        .where(Assignment.classroom_id.in_(classroom_ids))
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
        "evidence_status": "AVAILABLE" if published_scores else "INSUFFICIENT_DATA",
    }


@router.get("/analytics/school", response_model=SchoolAnalyticsResponse)
async def school_analytics(
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "ADMIN" not in user.roles or user.school_id is None:
        fail(403, "FORBIDDEN")
    client = getattr(request.app.state, "core_authorization_client", None)
    if client is None:
        fail(503, "AUTHORIZATION_UNAVAILABLE")
    try:
        classroom_ids = await client.school_class_ids(
            user.sub,
            user.school_id,
            correlation_id=getattr(request.state, "correlation_id", None),
        )
    except CoreClientError:
        fail(503, "AUTHORIZATION_UNAVAILABLE")
    metrics = _assignment_analytics_metrics(session, classroom_ids)
    return SchoolAnalyticsResponse(
        as_of=datetime.now(UTC),
        class_count=len(classroom_ids),
        **metrics,
    )


@router.get("/classrooms/{classroom_id}/analytics/me")
async def student_analytics(
    classroom_id: UUID,
    request: Request,
    from_at: datetime | None = None,
    as_of: datetime | None = None,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
    now = datetime.now(UTC)
    start = from_at
    end = as_of or now
    if (start is not None and start.utcoffset() is None) or end.utcoffset() is None or start and end < start:
        fail(422, "ANALYTICS_TIME_RANGE_INVALID")
    return _student_analytics_read_model(classroom_id, user.sub, session, now, start, end)


@router.get("/classrooms/{classroom_id}/analytics/students/{student_id}")
async def classroom_student_analytics(
    classroom_id: UUID,
    student_id: UUID,
    request: Request,
    from_at: datetime | None = None,
    as_of: datetime | None = None,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "ADMIN" in user.roles:
        fail(403, "FORBIDDEN")
    if "STUDENT" in user.roles:
        if student_id != user.sub:
            fail(403, "FORBIDDEN")
        await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
    elif "LECTURER" in user.roles:
        await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
        await authorize(
            request,
            CorePrincipal(sub=student_id, roles=["STUDENT"], school_id=user.school_id),
            session,
            classroom_id,
            "ASSIGNMENT_SUBMIT",
        )
    else:
        fail(403, "FORBIDDEN")

    now = datetime.now(UTC)
    end = as_of or now
    if (from_at is not None and from_at.utcoffset() is None) or end.utcoffset() is None or from_at and end < from_at:
        fail(422, "ANALYTICS_TIME_RANGE_INVALID")
    return _student_analytics_read_model(classroom_id, student_id, session, now, from_at, end)


def _student_analytics_read_model(
    classroom_id: UUID,
    student_id: UUID,
    session: Session,
    now: datetime,
    start: datetime | None,
    end: datetime,
) -> dict[str, Any]:
    rows = session.execute(
        select(Attempt, AssessmentVersion, Assessment, Assignment)
        .join(AssessmentVersion, AssessmentVersion.id == Attempt.assessment_version_id)
        .join(Assessment, Assessment.id == AssessmentVersion.assessment_id)
        .outerjoin(Assignment, Assignment.id == Attempt.assignment_id)
        .where(Attempt.user_id == student_id, Assessment.classroom_id == classroom_id)
        .order_by(Attempt.submitted_at.desc(), Attempt.started_at.desc())
        .limit(500)
    ).all()
    evidence = []
    topic_totals: dict[str, dict[str, Any]] = {}
    for attempt, version, assessment, assignment in rows:
        practice = assessment.type == "PRACTICE"
        if practice:
            if attempt.status not in {"SUBMITTED", "GRADING", "GRADED", "PUBLISHED"}:
                continue
        elif attempt.status != "PUBLISHED":
            continue
        occurred = _utc_datetime(attempt.submitted_at)
        if occurred is None or start and occurred < start or end and occurred > end:
            continue
        score_value = _score_ten(session, attempt)
        if score_value is None:
            continue
        kind = "PRACTICE" if practice else "ASSESSMENT" if assessment.type == "ASSESSMENT" else "ASSIGNMENT"
        items = _item_rows(session, version.id)
        resource_id = (items[0][2].id if practice and len(items) == 1 else assessment.id) if assignment is None else assignment.id
        topic_rows: set[str] = set()
        for _item, question_version, _question in items:
            authored_topic = question_version.content.get("topic")
            if isinstance(authored_topic, str) and authored_topic.strip():
                topic_rows.add(authored_topic.strip())
            topic_rows.update(session.scalars(
                select(Topic.name)
                .join(QuestionTopic, QuestionTopic.topic_id == Topic.id)
                .where(QuestionTopic.question_id == question_version.question_id)
            ).all())
        topic = next(iter(topic_rows)) if len(topic_rows) == 1 else ""
        evidence.append({
            "id": str(attempt.id), "attempt_id": str(attempt.id), "assignment_id": str(assignment.id) if assignment else None,
            "kind": kind, "resource_id": str(resource_id),
            "title": assessment.title, "topic": topic, "occurred_at": occurred,
            "grade_version": grade_version(session, attempt.id), "score": str(score_value), "max_score": "10",
        })
        if topic:
            entry = topic_totals.setdefault(topic, {"topic": topic, "count": 0, "independent_resource_ids": set()})
            entry["count"] += 1
            entry["independent_resource_ids"].add(str(resource_id))
    topic_evidence = [{"topic": item["topic"], "count": item["count"], "independent_resource_count": len(item["independent_resource_ids"]), "conclusion": "INSUFFICIENT_DATA"} for item in topic_totals.values()]
    earliest = min((item["occurred_at"] for item in evidence), default=None)
    return {
        "classroom_id": str(classroom_id), "user_id": str(student_id), "server_now": now,
        "from_at": start or earliest, "as_of": end,
        "evidence": evidence[:100], "evidence_status": "AVAILABLE" if evidence else "INSUFFICIENT_DATA",
        "topics": topic_evidence, "recommendations": [], "truncated": len(evidence) >= 500 or len(evidence) > 100,
    }


@router.get(
    "/classrooms/{classroom_id}/recommendations/me",
    response_model=RecommendationsResponse,
)
async def student_recommendations(
    classroom_id: UUID,
    request: Request,
    user: CorePrincipal = User,
    session: Session = DB,
):
    if "STUDENT" not in user.roles:
        fail(403, "FORBIDDEN")
    await authorize(request, user, session, classroom_id, "ANALYTICS_VIEW")
    return _recommendation_read_model(classroom_id, user.sub, session, datetime.now(UTC))


def _recommendation_read_model(
    classroom_id: UUID, student_id: UUID, session: Session, as_of: datetime
) -> dict[str, Any]:
    window_days = 30
    window_start = as_of - timedelta(days=window_days)
    rows = session.execute(
        select(
            Attempt.id,
            Attempt.submitted_at,
            Attempt.status,
            Assessment.type,
            AssessmentItem.position,
            AssessmentItem.max_score,
            QuestionVersion.question_id,
            QuestionVersion.content,
            Grade.score,
        )
        .join(AssessmentVersion, AssessmentVersion.id == Attempt.assessment_version_id)
        .join(Assessment, Assessment.id == AssessmentVersion.assessment_id)
        .join(AssessmentItem, AssessmentItem.assessment_version_id == AssessmentVersion.id)
        .join(QuestionVersion, QuestionVersion.id == AssessmentItem.question_version_id)
        .join(
            Grade,
            and_(
                Grade.attempt_id == Attempt.id,
                Grade.assessment_item_id == AssessmentItem.id,
            ),
        )
        .where(
            Attempt.user_id == student_id,
            Assessment.classroom_id == classroom_id,
            Attempt.submitted_at >= window_start,
            Attempt.submitted_at <= as_of,
            Attempt.status.in_(["SUBMITTED", "GRADING", "GRADED", "PUBLISHED"]),
            Assessment.type.in_(["PRACTICE", "ASSESSMENT", "ASSIGNMENT"]),
        )
        .order_by(Attempt.submitted_at.desc(), Attempt.id.desc(), AssessmentItem.position)
    ).all()

    question_ids = {question_id for *_, question_id, _content, _score in rows}
    taxonomy_rows = (
        session.execute(
            select(QuestionTopic.question_id, Topic.name)
            .join(Topic, Topic.id == QuestionTopic.topic_id)
            .where(QuestionTopic.question_id.in_(question_ids))
        ).all()
        if question_ids
        else []
    )
    topics_by_question: dict[UUID, set[str]] = {}
    for question_id, topic_name in taxonomy_rows:
        if isinstance(topic_name, str) and topic_name.strip():
            topics_by_question.setdefault(question_id, set()).add(topic_name.strip())

    # Retakes and question versions share a canonical Question ID; the latest
    # completed attempt per source/topic/question is the current observation.
    per_attempt_question: dict[
        tuple[str, str, UUID, UUID], tuple[datetime, Decimal, Decimal]
    ] = {}
    for (
        attempt_id,
        submitted_at,
        status,
        assessment_type,
        _position,
        max_score,
        question_id,
        content,
        score,
    ) in rows:
        if assessment_type == "PRACTICE":
            if status not in {"GRADED", "PUBLISHED"}:
                continue
            source_type = "PRACTICE"
        else:
            if status != "PUBLISHED":
                continue
            source_type = "OFFICIAL"
        if submitted_at is None or max_score <= 0 or score < 0 or score > max_score:
            continue
        occurred_at = _utc_datetime(submitted_at)
        if occurred_at is None or occurred_at < window_start or occurred_at > as_of:
            continue
        topic_names = set(topics_by_question.get(question_id, set()))
        authored_topic = content.get("topic") if isinstance(content, dict) else None
        if isinstance(authored_topic, str) and authored_topic.strip():
            topic_names.add(authored_topic.strip())
        for topic_name in topic_names:
            key = (source_type, topic_name, question_id, attempt_id)
            prior = per_attempt_question.get(key)
            per_attempt_question[key] = (
                occurred_at,
                (prior[1] if prior else Decimal(0)) + score,
                (prior[2] if prior else Decimal(0)) + max_score,
            )

    latest_question_scores: dict[
        tuple[str, str, UUID], tuple[datetime, UUID, Decimal, Decimal]
    ] = {}
    for (source_type, topic_name, question_id, attempt_id), (
        occurred_at,
        points,
        possible,
    ) in per_attempt_question.items():
        key = (source_type, topic_name, question_id)
        prior = latest_question_scores.get(key)
        if prior is None or (occurred_at, attempt_id) > (prior[0], prior[1]):
            latest_question_scores[key] = (occurred_at, attempt_id, points, possible)

    grouped: dict[str, dict[str, list[tuple[Decimal, Decimal]]]] = {}
    for (source_type, topic_name, _question_id), (
        _occurred,
        _attempt_id,
        points,
        possible,
    ) in latest_question_scores.items():
        grouped.setdefault(topic_name, {}).setdefault(source_type, []).append((points, possible))

    items: list[RecommendationItem] = []
    for topic_name, sources in sorted(grouped.items()):
        for source_type, question_scores in sorted(sources.items()):
            distinct_count = len(question_scores)
            if distinct_count < 3:
                items.append(
                    RecommendationItem(
                        topic=topic_name,
                        source_type=source_type,
                        distinct_question_count=distinct_count,
                        evidence_status="INSUFFICIENT_DATA",
                    )
                )
                continue
            total_points = sum((points for points, _ in question_scores), Decimal(0))
            total_possible = sum((possible for _, possible in question_scores), Decimal(0))
            if total_possible <= 0:
                items.append(
                    RecommendationItem(
                        topic=topic_name,
                        source_type=source_type,
                        distinct_question_count=distinct_count,
                        evidence_status="INSUFFICIENT_DATA",
                    )
                )
                continue
            score_percent = total_points * Decimal(100) / total_possible
            action = (
                "REVIEW" if score_percent < 60
                else "REINFORCE" if score_percent <= 80
                else "ADVANCED"
            )
            items.append(
                RecommendationItem(
                    topic=topic_name,
                    source_type=source_type,
                    distinct_question_count=distinct_count,
                    evidence_status="AVAILABLE",
                    score_percent=str(score_percent),
                    action=action,
                )
            )
    evidence_status = (
        "AVAILABLE"
        if any(item.evidence_status == "AVAILABLE" for item in items)
        else "INSUFFICIENT_DATA"
    )
    return {
        "as_of": as_of,
        "window_start": window_start,
        "window_days": window_days,
        "evidence_status": evidence_status,
        "items": items,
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
