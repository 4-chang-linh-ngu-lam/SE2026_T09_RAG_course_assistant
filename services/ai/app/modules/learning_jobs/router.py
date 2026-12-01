from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.common.api import ERROR_RESPONSES, ApiServices
from app.common.auth import require_service_callers
from app.common.errors import AppError
from app.modules.learning_jobs.models import (
    LearningAIJob,
    LearningAIJobStatus,
    LearningAIJobType,
)

router = APIRouter(prefix="/internal/v1", tags=["Learning AI jobs"], responses=ERROR_RESPONSES)
QuestionSubmit = Depends(
    require_service_callers("ai:question-generation:submit", {"learning"})
)
QuestionStatus = Depends(
    require_service_callers("ai:question-generation:status", {"learning"})
)
GradingSubmit = Depends(require_service_callers("ai:grading:submit", {"learning"}))
GradingStatus = Depends(require_service_callers("ai:grading:status", {"learning"}))

_QUESTION_TYPE_MAPPING = {
    "SINGLE_CHOICE": "single_choice",
    "MULTIPLE_CHOICE": "multiple_choice",
    "TRUE_FALSE": "true_false_4",
    "SHORT_ESSAY": "short_essay",
}
_GENERATION_DIFFICULTIES = {"biet", "hieu", "van_dung"}


class DocumentReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    version_id: UUID
    index_ref: StrictStr = Field(min_length=1, max_length=512)


class QuestionGenerationSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    classroom_id: UUID
    school_id: UUID
    requested_by: UUID
    grade_level: int = Field(strict=True, ge=6, le=12)
    question_count: int = Field(strict=True, ge=1, le=50)
    question_types: list[Literal["SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "SHORT_ESSAY"]] = Field(min_length=1, max_length=5)
    difficulty: Literal["biet", "hieu", "van_dung"]
    topic: StrictStr = Field(min_length=1, max_length=200)
    document_version_ids: list[UUID] = Field(default_factory=list, max_length=100)
    document_sources: list[DocumentReference] = Field(default_factory=list, max_length=100)


class EssayGradingSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    attempt_id: UUID
    classroom_id: UUID
    school_id: UUID
    requested_by: UUID
    rubric: dict[str, Any]
    essay_item_ids: list[UUID]
    answers: dict[str, Any]
    essay_items: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    document_sources: list[DocumentReference] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_essay_snapshot(self):
        item_ids = [str(item_id) for item_id in self.essay_item_ids]
        if not item_ids or len(set(item_ids)) != len(item_ids):
            raise ValueError("Essay item identifiers must be nonempty and unique")
        if set(self.answers) != set(item_ids):
            raise ValueError("Essay answers must exactly match the requested items")
        snapshot_ids = [item.get("item_id") for item in self.essay_items]
        if set(snapshot_ids) != set(item_ids) or len(snapshot_ids) != len(item_ids):
            raise ValueError("Essay item snapshot must exactly match the requested items")
        if any(not isinstance(item.get("content"), dict) or not isinstance(item.get("rubric"), dict)
               or item.get("answer") != self.answers.get(item["item_id"])
               for item in self.essay_items):
            raise ValueError("Essay snapshot is incomplete")
        return self


class SubmitAck(BaseModel):
    ai_job_id: str


class JobRead(BaseModel):
    ai_job_id: str
    status: LearningAIJobStatus
    result: dict[str, Any] | None
    error_code: str | None


def _validate_idempotency(local_job_id: UUID, key: str | None) -> str:
    if key is None or len(key) > 200:
        raise AppError(422)
    try:
        parsed = UUID(key)
    except ValueError:
        raise AppError(422) from None
    if parsed != local_job_id:
        raise AppError(422)
    return key


async def _validate_sources(api: ApiServices, classroom_id: UUID, school_id: UUID, refs):
    if not refs:
        return
    if api.settings.document_mode != "http":
        raise AppError(503)
    snapshot = await api.document.active_grants(classroom_id, school_id, api.correlation_id)
    by_version = {grant.document_version_id: grant for grant in snapshot.grants}
    selected = []
    for reference in refs:
        grant = by_version.get(reference.version_id)
        if (
            grant is None
            or grant.document_id != reference.document_id
            or grant.index_ref != reference.index_ref
        ):
            raise AppError(403)
        selected.append(grant)
    await api.document.validate_scope(classroom_id, tuple(selected), api.correlation_id)


def _same_job(row: LearningAIJob, kind: LearningAIJobType, local_job_id: UUID, payload: dict) -> bool:
    return (
        row.kind == kind
        and row.local_job_id == local_job_id
        and row.idempotency_key == str(local_job_id)
        and row.request_json == payload
    )


def _submit(database, kind: LearningAIJobType, local_job_id: UUID, payload: dict) -> str:
    try:
        with database.SessionLocal.begin() as session:
            existing = session.scalar(
                select(LearningAIJob)
                .where(
                    or_(
                        LearningAIJob.idempotency_key == str(local_job_id),
                        LearningAIJob.local_job_id == local_job_id,
                    )
                )
                .with_for_update()
            )
            if existing is not None:
                if not _same_job(existing, kind, local_job_id, payload):
                    raise AppError(409)
                return str(existing.id)
            row = LearningAIJob(
                local_job_id=local_job_id,
                kind=kind,
                status=LearningAIJobStatus.ACCEPTED,
                idempotency_key=str(local_job_id),
                request_json=payload,
            )
            session.add(row)
            session.flush()
            remote_id = str(row.id)
            # The AI service keeps the same stable identifier in its existing quiz queue.
            if kind == LearningAIJobType.QUESTION_GENERATION and not _enqueue_quiz_job(
                session, row, payload
            ):
                row.status = LearningAIJobStatus.FAILED
                row.error_code = "UNSUPPORTED_GENERATION_CONTRACT"
            return remote_id
    except IntegrityError:
        with database.SessionLocal() as session:
            existing = session.scalar(
                select(LearningAIJob).where(
                    or_(
                        LearningAIJob.idempotency_key == str(local_job_id),
                        LearningAIJob.local_job_id == local_job_id,
                    )
                )
            )
            if existing is None or not _same_job(existing, kind, local_job_id, payload):
                raise AppError(409) from None
            return str(existing.id)


def _enqueue_quiz_job(session, row: LearningAIJob, payload: dict) -> bool:
    from rag.generation.tasks.quiz.blueprint import parse_quiz_spec

    from app.modules.quiz.models import JobStatus, QuizJob

    types = payload.get("question_types") or []
    difficulty = payload.get("difficulty")
    sources = payload.get("document_sources") or []
    if (
        not sources
        or not types
        or any(item not in _QUESTION_TYPE_MAPPING for item in types)
        or difficulty not in _GENERATION_DIFFICULTIES
    ):
        return False
    count = payload["question_count"]
    quotient, remainder = divmod(count, len(types))
    matrix = []
    for index, item_type in enumerate(types):
        item_count = quotient + (1 if index < remainder else 0)
        if item_count:
            matrix.append(
                {
                    "section": payload["topic"],
                    "type": _QUESTION_TYPE_MAPPING[item_type],
                    "level": difficulty,
                    "count": item_count,
                }
            )
    spec = {
        "class_id": str(payload["classroom_id"]),
        "purpose": "ASSESSMENT_DRAFT",
        "grade": payload["grade_level"],
        "subject": "",
        "language": "vi",
        "scope": [
            {"document_version_id": reference["version_id"], "section_paths": []}
            for reference in sources
        ],
        "matrix": matrix,
    }
    try:
        parse_quiz_spec(spec)
    except ValueError:
        return False
    session.add(
        QuizJob(
            id=row.id,
            school_id=UUID(payload["school_id"]),
            class_id=UUID(payload["classroom_id"]),
            requested_by=UUID(payload["requested_by"]),
            status=JobStatus.QUEUED,
            spec_json=spec,
            total_items=sum(item["count"] for item in matrix),
        )
    )
    return True


def _read_job(database, remote_id: UUID) -> JobRead:
    with database.SessionLocal() as session:
        row = session.get(LearningAIJob, remote_id)
        if row is None:
            raise AppError(404)
        return JobRead(
            ai_job_id=str(row.id),
            status=row.status,
            result=row.result_json,
            error_code=row.error_code,
        )


@router.post(
    "/question-generation-jobs",
    status_code=202,
    response_model=SubmitAck,
    dependencies=[QuestionSubmit],
)
async def submit_question_generation(
    payload: QuestionGenerationSubmit,
    api: ApiServices,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SubmitAck:
    _validate_idempotency(payload.job_id, idempotency_key)
    if "SHORT_ESSAY" in payload.question_types and not api.settings.ai_learning_short_essay_enabled:
        raise AppError(503)
    await _validate_sources(api, payload.classroom_id, payload.school_id, payload.document_sources)
    remote_id = _submit(
        api.require_db(),
        LearningAIJobType.QUESTION_GENERATION,
        payload.job_id,
        payload.model_dump(mode="json"),
    )
    return SubmitAck(ai_job_id=remote_id)


@router.get(
    "/question-generation-jobs/{ai_job_id}",
    response_model=JobRead,
    dependencies=[Depends(require_service_callers("ai:question-generation:status", {"learning"}))],
)
def get_question_generation(ai_job_id: UUID, api: ApiServices) -> JobRead:
    job = _read_job(api.require_db(), ai_job_id)
    if _kind_for_status(api.require_db(), ai_job_id) != LearningAIJobType.QUESTION_GENERATION:
        raise AppError(404)
    return job


@router.post(
    "/grading-jobs",
    status_code=202,
    response_model=SubmitAck,
    dependencies=[GradingSubmit],
)
async def submit_essay_grading(
    payload: EssayGradingSubmit,
    api: ApiServices,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SubmitAck:
    _validate_idempotency(payload.job_id, idempotency_key)
    await _validate_sources(api, payload.classroom_id, payload.school_id, payload.document_sources)
    remote_id = _submit(
        api.require_db(),
        LearningAIJobType.ESSAY_GRADING,
        payload.job_id,
        payload.model_dump(mode="json"),
    )
    return SubmitAck(ai_job_id=remote_id)


@router.get(
    "/grading-jobs/{ai_job_id}",
    response_model=JobRead,
    dependencies=[Depends(require_service_callers("ai:grading:status", {"learning"}))],
)
def get_essay_grading(ai_job_id: UUID, api: ApiServices) -> JobRead:
    job = _read_job(api.require_db(), ai_job_id)
    if _kind_for_status(api.require_db(), ai_job_id) != LearningAIJobType.ESSAY_GRADING:
        raise AppError(404)
    return job


def _kind_for_status(database, remote_id: UUID) -> LearningAIJobType:
    with database.SessionLocal() as session:
        row = session.get(LearningAIJob, remote_id)
        if row is None:
            raise AppError(404)
        return row.kind
