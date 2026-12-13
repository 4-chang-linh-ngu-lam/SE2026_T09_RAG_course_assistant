from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Query
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from rag.generation.tasks.quiz.blueprint import (
    MAX_FOCUS_TOPIC_CHARS,
    MAX_INSTRUCTION_CHARS,
    MAX_ITEMS_PER_JOB,
    parse_quiz_spec,
)
from rag.generation.tasks.quiz.presets import list_presets

from app.common.api import ERROR_RESPONSES, Actor, ApiServices, Credentials
from app.common.class_access import require_active_teacher
from app.common.errors import AppError
from app.integrations.learning_client import ExamPaperImportReceipt, QuizExportReceipt
from app.modules.quiz.models import DraftStatus, JobStatus
from app.modules.quiz.service import (
    cancel_job,
    enqueue_job,
    export_draft,
    export_drafts_batch,
    export_exam_paper,
    get_job,
    list_drafts,
    list_jobs,
    list_sections,
    list_sources,
    preflight_quiz,
    propose_quiz,
    regenerate_cell,
    regenerate_draft,
    review_draft,
    review_drafts_batch,
    run_queued_job,
)

router = APIRouter(prefix="/api/v1/classes/{class_id}", tags=["Quiz"], responses=ERROR_RESPONSES)
JobLimit = Annotated[int, Query(ge=1, le=50)]
RowIndex = Annotated[int, Path(ge=0, lt=MAX_ITEMS_PER_JOB)]
Section = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
SectionPath = Annotated[list[Section], Field(min_length=1, max_length=12)]
SectionKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
ItemType = Literal[
    "single_choice", "multiple_choice", "true_false_4", "short_answer", "short_essay"
]
Level = Literal["biet", "hieu", "van_dung"]
# theory: facts stated in the lessons; exercise: new problems modelled on the book's exercises.
Source = Literal["theory", "exercise"]
Content = Literal["theory", "exercise", "mixed"]
AnswerFormat = Literal["text", "thpt_4char_numeric"]
JobMode = Literal["QUICK_QUIZ", "THPT_EXAM"]
_EXERCISE_ITEM_TYPES = ("single_choice", "short_answer", "short_essay")
# Matrix fields only emitted when set, so legacy specs and proposals keep their shape.
_OPTIONAL_CELL_FIELDS = ("section_key", "points", "answer_format")


class QuizInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VersionScope(QuizInput):
    document_version_id: UUID
    section_paths: list[SectionPath] = Field(default_factory=list, max_length=100)


class MatrixCell(QuizInput):
    section: Section | SectionPath
    type: ItemType
    level: Level
    count: int = Field(strict=True, ge=1, le=MAX_ITEMS_PER_JOB)
    source: Source = "theory"
    section_key: SectionKey | None = None
    points: float | None = Field(default=None, gt=0, le=9999.99)
    answer_format: AnswerFormat | None = None

    @model_validator(mode="after")
    def validate_exercise_type(self):
        if self.source == "exercise" and self.type not in _EXERCISE_ITEM_TYPES:
            raise ValueError("Exercise rows support single_choice, short_answer and short_essay")
        return self


class QuizOptions(QuizInput):
    distractor_count: int = Field(default=3, strict=True, ge=2, le=4)
    option_count: int = Field(default=4, strict=True, ge=4, le=5)
    explanations: bool = Field(default=True, strict=True)
    parallel_forms: int = Field(default=1, strict=True, ge=1, le=2)
    allow_fact_reuse: bool = Field(default=False, strict=True)


class QuizScopeRequest(QuizInput):
    purpose: Literal["PRACTICE", "ASSESSMENT_DRAFT"] = "PRACTICE"
    subject: str = Field(default="", max_length=80)
    language: Literal["vi", "en"] = "vi"
    scope: list[VersionScope] = Field(min_length=1, max_length=100)
    options: QuizOptions = Field(default_factory=QuizOptions)
    content: Content = "theory"
    # Teacher's free-text focus ("chú trọng phần ..."): ranks source units and
    # facts and is shown to the item prompt as data; it never widens the scope.
    focus_topic: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, max_length=MAX_FOCUS_TOPIC_CHARS),
        ]
        | None
    ) = None


class SectionsRequest(QuizInput):
    scope: list[VersionScope] = Field(min_length=1, max_length=100)
    content: Content = "mixed"


class QuizSourceView(BaseModel):
    document_id: UUID
    document_version_id: UUID
    source_id: str
    title: str
    version_number: int
    access_scope: Literal["CLASS_GRANT", "TEACHER_LIBRARY"]


class SectionSummary(BaseModel):
    document_version_id: UUID
    section_path: SectionPath
    label: str
    theory_units: int
    exercise_units: int


class ProposalRequest(QuizScopeRequest):
    total: int = Field(strict=True, ge=1, le=MAX_ITEMS_PER_JOB)
    item_types: list[ItemType] | None = Field(default=None, min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_parallel_total(self):
        if self.total * self.options.parallel_forms > MAX_ITEMS_PER_JOB:
            raise ValueError(
                f"Total generated items (total * parallel_forms) must not exceed {MAX_ITEMS_PER_JOB}"
            )
        return self


class QuizJobRequest(QuizScopeRequest):
    matrix: list[MatrixCell] = Field(min_length=1, max_length=MAX_ITEMS_PER_JOB)
    job_mode: JobMode = "QUICK_QUIZ"
    # Exam paper layout (preset_id, sections, scoring_rules, ...) kept for export.
    blueprint: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_parallel_total(self):
        if sum(row.count for row in self.matrix) * self.options.parallel_forms > MAX_ITEMS_PER_JOB:
            raise ValueError(
                f"Total generated items (sum(count) * parallel_forms) must not exceed {MAX_ITEMS_PER_JOB}"
            )
        return self


class PreflightRequest(QuizJobRequest):
    include_bank_coverage: bool = True


class ExportPaperRequest(QuizInput):
    target_kind: Literal["ASSESSMENT", "PRACTICE"] = "ASSESSMENT"
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    topic: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = ""
    paper_header: dict[str, Any] | None = None
    duration_minutes: int | None = Field(default=None, strict=True, gt=0, le=525600)
    form_index: int | None = Field(default=None, strict=True, ge=1, le=20)
    draft_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=MAX_ITEMS_PER_JOB)
    idempotency_key: UUID | None = None


class JobCreated(BaseModel):
    id: UUID
    status: Literal["QUEUED"] = "QUEUED"


class ShortageView(BaseModel):
    row_index: int
    section: Section | SectionPath
    type: ItemType
    level: Level
    requested: int
    filled: int


class JobView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    class_id: UUID
    status: JobStatus
    completed_items: int
    total_items: int
    shortages: list[ShortageView] = Field(default_factory=list, validation_alias="shortages_json")
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    job_mode: str = "QUICK_QUIZ"
    blueprint: dict[str, Any] | None = Field(default=None, validation_alias="blueprint_json")
    exam_critic: dict[str, Any] | None = Field(default=None, validation_alias="exam_critic_json")

    @field_validator("shortages", mode="before")
    @classmethod
    def _default_shortages(cls, value):
        return value if value is not None else []

    @field_validator("job_mode", mode="before")
    @classmethod
    def _default_job_mode(cls, value):
        return value or "QUICK_QUIZ"


class DraftView(BaseModel):
    id: UUID
    slot_id: str
    status: DraftStatus
    level: str
    item: dict | None
    review_reason: str | None
    learning_item_id: UUID | None
    flags: list[str] = Field(default_factory=list)
    source: Source = "theory"
    regenerations: int = 0
    form_index: int = 1
    duplicate_of: str | None = None
    row_index: int | None = None
    section_key: str | None = None
    points: float | None = None
    answer_format: str | None = None


class ReviewRequest(QuizInput):
    decision: Literal["accept", "edit", "reject", "regenerate"]
    reason: str | None = Field(default=None, max_length=128)
    edited_item: dict | None = None

    @model_validator(mode="after")
    def validate_edit(self):
        if (self.decision == "edit") != (self.edited_item is not None):
            raise ValueError("Provide edited_item with the edit decision")
        if self.decision == "reject" and not self.reason:
            raise ValueError("Provide reason with the reject decision")
        return self


class ReviewResult(BaseModel):
    status: DraftStatus


class RegenerateRequest(QuizInput):
    instruction: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, max_length=MAX_INSTRUCTION_CHARS),
        ]
        | None
    ) = None


class CancelJobResult(BaseModel):
    cancelled: bool
    status: JobStatus


class BulkReviewRequest(QuizInput):
    draft_ids: list[UUID] = Field(min_length=1, max_length=MAX_ITEMS_PER_JOB)
    decision: Literal["accept", "reject"]
    reason: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_reject_reason(self):
        if self.decision == "reject" and not self.reason:
            raise ValueError("Provide reason with the reject decision")
        return self


class BulkReviewItemResult(BaseModel):
    draft_id: UUID
    ok: bool
    status: DraftStatus | None = None
    error_code: str | None = None


class BulkReviewResult(BaseModel):
    updated: int
    results: list[BulkReviewItemResult]


class BulkExportRequest(QuizInput):
    draft_ids: list[UUID] = Field(min_length=1, max_length=MAX_ITEMS_PER_JOB)


class BulkExportItemResult(BaseModel):
    draft_id: UUID
    ok: bool
    receipt: QuizExportReceipt | None = None
    error_code: str | None = None


class BulkExportResult(BaseModel):
    exported: int
    failed: int
    results: list[BulkExportItemResult]


async def _spec_data(
    class_id: UUID,
    body: QuizScopeRequest,
    user: Actor,
    credentials: Credentials,
    api: ApiServices,
) -> dict:
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    klass = await api.core.get_class(class_id, user, credentials.credentials, api.correlation_id)
    raw_grade = klass.grade_level
    grade = raw_grade if isinstance(raw_grade, int) and 6 <= raw_grade <= 12 else 10
    data = body.model_dump(
        mode="json",
        exclude={"total", "item_types", "job_mode", "blueprint", "include_bank_coverage"},
    )
    if isinstance(data.get("matrix"), list):
        data["matrix"] = [
            {
                key: value
                for key, value in row.items()
                if key not in _OPTIONAL_CELL_FIELDS or value is not None
            }
            for row in data["matrix"]
        ]
    return {**data, "class_id": str(class_id), "grade": grade}


@router.get("/quiz/sources")
async def sources(class_id: UUID, user: Actor, api: ApiServices) -> list[QuizSourceView]:
    rows = await list_sources(api.core, api.document, user, class_id, api.correlation_id)
    return [QuizSourceView.model_validate(row) for row in rows]


@router.get("/quiz/presets")
async def presets(class_id: UUID, user: Actor, api: ApiServices) -> list[dict[str, Any]]:
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    return list_presets()


@router.post("/quiz/preflight")
async def preflight(
    class_id: UUID,
    body: PreflightRequest,
    user: Actor,
    credentials: Credentials,
    api: ApiServices,
) -> dict[str, Any]:
    try:
        spec = parse_quiz_spec(await _spec_data(class_id, body, user, credentials, api))
    except ValueError:
        raise AppError(422) from None
    return await preflight_quiz(
        api.runtime,
        api.require_db(),
        api.core,
        api.document,
        api.learning,
        user,
        class_id,
        spec,
        api.correlation_id,
        include_bank_coverage=body.include_bank_coverage,
    )


@router.post("/quiz/sections")
async def sections(
    class_id: UUID,
    body: SectionsRequest,
    user: Actor,
    api: ApiServices,
) -> list[SectionSummary]:
    rows = await list_sections(
        api.runtime,
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        [entry.model_dump(mode="json") for entry in body.scope],
        body.content,
        api.correlation_id,
    )
    return [SectionSummary.model_validate(row) for row in rows]


@router.post("/quiz/proposals", response_model_exclude_none=True)
async def propose(
    class_id: UUID,
    body: ProposalRequest,
    user: Actor,
    credentials: Credentials,
    api: ApiServices,
) -> list[MatrixCell]:
    spec = parse_quiz_spec(await _spec_data(class_id, body, user, credentials, api))
    proposed = await propose_quiz(
        api.runtime,
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        spec,
        body.total,
        api.correlation_id,
        item_types=tuple(body.item_types) if body.item_types else None,
    )
    return [MatrixCell.model_validate(row, from_attributes=True) for row in proposed]


async def _run_job(api: ApiServices, user: Actor, class_id: UUID, job_id: UUID) -> None:
    try:
        await run_queued_job(
            api.runtime,
            api.require_db(),
            api.core,
            api.document,
            user,
            class_id,
            job_id,
            api.correlation_id,
            learning=api.learning,
        )
    except AppError:
        # The runner records terminal status for the job. The response is already sent.
        return


@router.post("/quiz/jobs", status_code=202)
async def submit_job(
    class_id: UUID,
    body: QuizJobRequest,
    background: BackgroundTasks,
    user: Actor,
    credentials: Credentials,
    api: ApiServices,
) -> JobCreated:
    spec = await _spec_data(class_id, body, user, credentials, api)
    job_id = await enqueue_job(
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        spec,
        api.correlation_id,
        job_mode=body.job_mode,
        blueprint_json=body.blueprint,
    )
    if api.runtime.settings.ai_inline_quiz_execution:
        background.add_task(_run_job, api, user, class_id, job_id)
    return JobCreated(id=job_id)


@router.get("/quiz/jobs")
async def list_class_jobs(
    class_id: UUID, user: Actor, api: ApiServices, limit: JobLimit = 20
) -> list[JobView]:
    rows = await list_jobs(
        api.require_db(),
        api.core,
        user,
        class_id,
        api.correlation_id,
        limit=limit,
        document=api.document,
    )
    return [JobView.model_validate(row) for row in rows]


@router.get("/quiz/jobs/{job_id}")
async def job_status(class_id: UUID, job_id: UUID, user: Actor, api: ApiServices) -> JobView:
    job = await get_job(
        api.require_db(),
        api.core,
        user,
        class_id,
        job_id,
        api.correlation_id,
        document=api.document,
    )
    return JobView.model_validate(job)


@router.post("/quiz/jobs/{job_id}/cancel")
async def cancel_class_job(
    class_id: UUID, job_id: UUID, user: Actor, api: ApiServices
) -> CancelJobResult:
    result = await cancel_job(
        api.runtime,
        api.require_db(),
        api.core,
        user,
        class_id,
        job_id,
        api.correlation_id,
        document=api.document,
    )
    return CancelJobResult.model_validate(result)


@router.get("/quiz/jobs/{job_id}/items")
async def draft_items(
    class_id: UUID, job_id: UUID, user: Actor, api: ApiServices
) -> list[DraftView]:
    rows = await list_drafts(
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        job_id,
        api.correlation_id,
    )
    return [DraftView.model_validate(item) for item in rows]


@router.post("/quiz/jobs/{job_id}/review-batch")
async def review_job_batch(
    class_id: UUID,
    job_id: UUID,
    body: BulkReviewRequest,
    user: Actor,
    api: ApiServices,
) -> BulkReviewResult:
    result = await review_drafts_batch(
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        job_id,
        body.draft_ids,
        body.decision,
        api.correlation_id,
        reason=body.reason,
    )
    return BulkReviewResult.model_validate(result)


@router.post("/quiz/jobs/{job_id}/export-batch")
async def export_job_batch(
    class_id: UUID,
    job_id: UUID,
    body: BulkExportRequest,
    user: Actor,
    api: ApiServices,
) -> BulkExportResult:
    result = await export_drafts_batch(
        api.require_db(),
        api.core,
        api.document,
        api.learning,
        user,
        class_id,
        job_id,
        body.draft_ids,
        api.correlation_id,
    )
    return BulkExportResult.model_validate(result)


@router.post("/quiz/jobs/{job_id}/cells/{row_index}/regenerate")
async def regenerate_job_cell(
    class_id: UUID,
    job_id: UUID,
    row_index: RowIndex,
    user: Actor,
    api: ApiServices,
    body: RegenerateRequest | None = None,
) -> list[DraftView]:
    rows = await regenerate_cell(
        api.runtime,
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        job_id,
        row_index,
        api.correlation_id,
        instruction=body.instruction if body is not None else None,
    )
    return [DraftView.model_validate(row) for row in rows]


@router.post("/quiz/jobs/{job_id}/export-paper")
async def export_job_paper(
    class_id: UUID,
    job_id: UUID,
    body: ExportPaperRequest,
    user: Actor,
    api: ApiServices,
) -> ExamPaperImportReceipt:
    return await export_exam_paper(
        api.require_db(),
        api.core,
        api.document,
        api.learning,
        user,
        class_id,
        job_id,
        target_kind=body.target_kind,
        title=body.title,
        topic=body.topic,
        code=body.code,
        paper_header=body.paper_header,
        duration_minutes=body.duration_minutes,
        form_index=body.form_index,
        draft_ids=body.draft_ids,
        idempotency_key=body.idempotency_key,
        correlation_id=api.correlation_id,
    )


@router.post("/quiz/items/{draft_id}/review")
async def review_item(
    class_id: UUID,
    draft_id: UUID,
    body: ReviewRequest,
    user: Actor,
    api: ApiServices,
) -> ReviewResult:
    status = await review_draft(
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        draft_id,
        body.decision,
        api.correlation_id,
        reason=body.reason,
        edited_item=body.edited_item,
    )
    return ReviewResult(status=status)


@router.post("/quiz/items/{draft_id}/regenerate")
async def regenerate_item(
    class_id: UUID,
    draft_id: UUID,
    user: Actor,
    api: ApiServices,
    body: RegenerateRequest | None = None,
) -> DraftView:
    item = await regenerate_draft(
        api.runtime,
        api.require_db(),
        api.core,
        api.document,
        user,
        class_id,
        draft_id,
        api.correlation_id,
        instruction=body.instruction if body is not None else None,
    )
    return DraftView.model_validate(item)


@router.post("/quiz/items/{draft_id}/export")
async def export_item(
    class_id: UUID,
    draft_id: UUID,
    user: Actor,
    api: ApiServices,
) -> QuizExportReceipt:
    return await export_draft(
        api.require_db(),
        api.core,
        api.document,
        api.learning,
        user,
        class_id,
        draft_id,
        api.correlation_id,
    )
