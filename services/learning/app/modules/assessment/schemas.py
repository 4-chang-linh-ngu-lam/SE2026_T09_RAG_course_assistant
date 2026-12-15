from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from app.modules.bank.grading_engine import normalize_question_type
from app.modules.exam_export.visual_contract import VISUAL_KINDS, validate_visual_block

GradingPolicy = Literal["BEST", "LATEST", "AVERAGE"]
QuestionId = Annotated[str, Field(min_length=1, max_length=100)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RevisionRequest(InputModel):
    expected_revision: int = Field(ge=1)


class ExamPaperHeader(InputModel):
    department_name: str = Field(
        default="",
        max_length=200,
        validation_alias=AliasChoices("department_name", "departmentName"),
    )
    school_name: str = Field(
        default="",
        max_length=200,
        validation_alias=AliasChoices("school_name", "schoolName"),
    )
    exam_title: str = Field(
        default="",
        max_length=255,
        validation_alias=AliasChoices("exam_title", "examTitle"),
    )
    academic_year: str = Field(
        default="",
        max_length=64,
        validation_alias=AliasChoices("academic_year", "academicYear"),
    )
    subject_name: str = Field(
        default="",
        max_length=120,
        validation_alias=AliasChoices("subject_name", "subjectName"),
    )
    duration_minutes: int | None = Field(
        default=None,
        gt=0,
        le=600,
        validation_alias=AliasChoices("duration_minutes", "durationMinutes"),
    )
    paper_note: str = Field(
        default="",
        max_length=500,
        validation_alias=AliasChoices("paper_note", "paperNote"),
    )


class ExamSectionConfig(InputModel):
    key: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=255)
    instruction: str = Field(default="", max_length=1000)
    item_type: Literal[
        "single_choice",
        "multiple_choice",
        "true_false",
        "short_answer",
        "short_essay",
        "mixed",
    ] = Field(default="mixed", validation_alias=AliasChoices("item_type", "itemType"))
    points_per_item: FiniteFloat | None = Field(
        default=None,
        gt=0,
        le=9999.99,
        validation_alias=AliasChoices("points_per_item", "pointsPerItem"),
    )
    shuffle_items: bool = Field(
        default=True,
        validation_alias=AliasChoices("shuffle_items", "shuffleItems"),
    )
    shuffle_options: bool = Field(
        default=True,
        validation_alias=AliasChoices("shuffle_options", "shuffleOptions"),
    )


class QuestionGroup(InputModel):
    id: QuestionId
    section_key: str = Field(
        min_length=1,
        max_length=32,
        validation_alias=AliasChoices("section_key", "sectionKey"),
    )
    title: str = Field(default="", max_length=255)
    stimulus: str = Field(min_length=1, max_length=12000)
    source_ref: dict | None = Field(
        default=None,
        validation_alias=AliasChoices("source_ref", "sourceRef"),
    )


_VISUAL_ONLY_FIELDS = (
    "id",
    "schema_version",
    "origin",
    "placement",
    "option_id",
    "spec",
    "computed",
    "engine",
    "spec_hash",
    "alt",
)


class ContentBlock(InputModel):
    kind: Literal["table", "note", "image", "variation_table", "function_plot", "chem_structure"]
    caption: str = Field(default="", max_length=300)
    headers: list[str] = Field(default_factory=list, max_length=12)
    rows: list[list[str]] = Field(default_factory=list, max_length=50)
    text: str = Field(default="", max_length=2000)
    # kind=image: a reference to a document figure (served by Document with live access).
    document_id: UUID | None = None
    document_version_id: UUID | None = None
    block_id: str | None = Field(default=None, min_length=1, max_length=200)
    page: int | None = Field(default=None, ge=1)
    # kind=variation_table|function_plot|chem_structure: Dual-Target Visual Block v1
    # (services/rag/visual/contract.py). ``computed`` is what gets drawn; ``spec``/``engine`` are
    # teacher-only and never leave Learning towards a student.
    id: str | None = Field(default=None, max_length=64)
    schema_version: int | None = None
    origin: str | None = None
    placement: str | None = None
    option_id: str | None = Field(default=None, max_length=64)
    spec: dict[str, Any] | None = None
    computed: dict[str, Any] | None = None
    engine: dict[str, Any] | None = None
    spec_hash: str | None = Field(default=None, max_length=100)
    alt: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def image_reference(self) -> "ContentBlock":
        is_image = self.kind == "image"
        has_ref = None not in (self.document_id, self.document_version_id, self.block_id)
        if is_image != has_ref:
            raise ValueError("image blocks need document_id, document_version_id and block_id")
        return self

    @model_validator(mode="after")
    def visual_contract(self) -> "ContentBlock":
        """Visuals pass the shared contract (fail closed); other kinds carry no visual fields."""
        if self.kind not in VISUAL_KINDS:
            if any(getattr(self, name) is not None for name in _VISUAL_ONLY_FIELDS):
                raise ValueError("visual fields are only allowed on visual blocks")
            return self
        if self.document_id or self.document_version_id or self.block_id or self.page:
            raise ValueError("visual blocks do not take a document figure reference")
        if self.headers or self.rows or self.text:
            raise ValueError("visual blocks do not take table or note content")
        raw = self.model_dump(include={"kind", "caption", *_VISUAL_ONLY_FIELDS}, exclude_none=True)
        try:
            clean = validate_visual_block(raw, require_spec=False)
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise ValueError(f"invalid visual block: {exc}") from exc
        for name in _VISUAL_ONLY_FIELDS:
            setattr(self, name, clean.get(name))
        self.caption = clean["caption"]
        return self

    @model_serializer(mode="wrap")
    def _omit_unused_visual_fields(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Table/note/image keep their stored shape: the visual fields appear on visuals only."""
        data = handler(self)
        for name in _VISUAL_ONLY_FIELDS:
            if data.get(name) is None:
                data.pop(name, None)
        return data


class MatrixSnapshotRow(InputModel):
    topic: str = Field(min_length=1, max_length=255)
    section_key: str = Field(
        min_length=1,
        max_length=32,
        validation_alias=AliasChoices("section_key", "sectionKey"),
    )
    cognitive_level: Literal["biet", "hieu", "van_dung"] = Field(
        validation_alias=AliasChoices("cognitive_level", "cognitiveLevel")
    )
    count: int = Field(ge=0, le=200)
    points: FiniteFloat = Field(ge=0, le=9999.99)


class AssessmentSettings(InputModel):
    title: str = Field(min_length=1, max_length=255)
    topic: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=64)
    opens_at: AwareDatetime = Field(validation_alias=AliasChoices("opens_at", "opensAt"))
    closes_at: AwareDatetime = Field(validation_alias=AliasChoices("closes_at", "closesAt"))
    duration_minutes: int = Field(
        gt=0, le=525600, validation_alias=AliasChoices("duration_minutes", "durationMinutes")
    )
    max_attempts: int = Field(ge=1, validation_alias=AliasChoices("max_attempts", "maxAttempts"))
    grading_policy: GradingPolicy = Field(
        validation_alias=AliasChoices("grading_policy", "gradingPolicy")
    )
    results_at: AwareDatetime | None = Field(
        default=None, validation_alias=AliasChoices("results_at", "resultsAt")
    )
    appeal_window_days: int | None = Field(default=None, ge=1, le=365)
    exam_format: Literal["STANDARD", "THPT_2025", "HYBRID"] = Field(
        default="STANDARD",
        validation_alias=AliasChoices("exam_format", "examFormat"),
    )
    paper_header: ExamPaperHeader | None = Field(
        default=None,
        validation_alias=AliasChoices("paper_header", "paperHeader"),
    )
    sections: list[ExamSectionConfig] = Field(default_factory=list, max_length=10)
    question_groups: list[QuestionGroup] = Field(
        default_factory=list,
        max_length=50,
        validation_alias=AliasChoices("question_groups", "questionGroups"),
    )
    matrix_snapshot: list[MatrixSnapshotRow] = Field(
        default_factory=list,
        max_length=200,
        validation_alias=AliasChoices("matrix_snapshot", "matrixSnapshot"),
    )
    scoring_rules: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("scoring_rules", "scoringRules"),
    )

    @model_validator(mode="after")
    def valid_window(self):
        if self.opens_at >= self.closes_at:
            raise ValueError("Invalid assessment window")
        if self.results_at is not None and self.results_at < self.closes_at:
            raise ValueError("Invalid assessment window: results_at precedes closes_at")
        return self


class Choice(InputModel):
    id: QuestionId
    text: str = Field(min_length=1)
    label: str = ""


class Question(InputModel):
    id: QuestionId
    type: Literal[
        "single_choice",
        "multiple_choice",
        "true_false",
        "true_false_4",
        "short_answer",
        "short_essay",
    ]
    prompt: str = Field(min_length=1)
    points: FiniteFloat = Field(gt=0, le=9999.99)
    key: str | list[str] | dict[str, bool] | None = None
    options: list[Choice] = Field(default_factory=list)
    statements: list[Choice] = Field(default_factory=list)
    explanation: str = ""
    rubric: str = ""
    model_answer: str = Field(default="", validation_alias=AliasChoices("model_answer", "modelAnswer"))
    reviewed: bool = Field(default=False, validation_alias=AliasChoices("reviewed", "isReviewed"))
    ai_proposed: bool = Field(
        default=False, validation_alias=AliasChoices("ai_proposed", "aiProposed")
    )
    manual_grading_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("manual_grading_required", "manualGradingRequired"),
    )
    accepted_answers: list[str] = Field(default_factory=list, max_length=5)
    tolerance: FiniteFloat = Field(default=1e-6, ge=0)
    source: dict | None = None
    topic: str = Field(default="", max_length=200)
    section_key: str | None = Field(
        default=None,
        max_length=32,
        validation_alias=AliasChoices("section_key", "sectionKey"),
    )
    group_id: str | None = Field(
        default=None,
        max_length=100,
        validation_alias=AliasChoices("group_id", "groupId"),
    )
    cognitive_level: Literal["biet", "hieu", "van_dung"] | None = Field(
        default=None,
        validation_alias=AliasChoices("cognitive_level", "cognitiveLevel"),
    )
    topic_path: str = Field(
        default="",
        max_length=255,
        validation_alias=AliasChoices("topic_path", "topicPath"),
    )
    lock_option_order: bool = Field(
        default=False,
        validation_alias=AliasChoices("lock_option_order", "lockOptionOrder"),
    )
    answer_format: Literal["text", "thpt_4char_numeric"] | None = Field(
        default=None,
        validation_alias=AliasChoices("answer_format", "answerFormat"),
    )
    blocks: list[ContentBlock] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def unique_choices(self):
        self.type = normalize_question_type(self.type)
        if self.type == "short_essay":
            self.manual_grading_required = True
        for choices in (self.options, self.statements):
            if len({choice.id for choice in choices}) != len(choices):
                raise ValueError("Duplicate choice")
        if self.type == "true_false" and len(self.statements) > 4:
            raise ValueError("Too many statements")
        option_ids = {choice.id for choice in self.options}
        bound = [block.option_id for block in self.blocks if block.option_id is not None]
        if any(oid not in option_ids for oid in bound) or len(set(bound)) != len(bound):
            raise ValueError("a figure must be bound to an existing option, at most one per option")
        return self


class SaveDraftRequest(RevisionRequest):
    settings: AssessmentSettings
    questions: list[Question] = Field(max_length=500)

    @model_validator(mode="after")
    def valid_questions(self):
        if len({q.id for q in self.questions}) != len(self.questions):
            raise ValueError("Duplicate question")
        if sum(q.points for q in self.questions) > 9999.99:
            raise ValueError("Question points exceed grade range")
        return self


class PublishDecision(RevisionRequest):
    decision: Literal["APPROVE", "REJECT"]
    reason: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def rejection_reason(self):
        if self.decision == "REJECT" and not self.reason:
            raise ValueError("Rejection needs a reason")
        return self


class Answer(InputModel):
    question_id: QuestionId | None = Field(
        default=None, validation_alias=AliasChoices("question_id", "questionId")
    )
    value: str | list[str] | dict[str, bool]


class SaveAnswersRequest(InputModel):
    expected_revision: int = Field(ge=0)
    answers: dict[QuestionId, Answer]


class SubmitRequest(InputModel):
    expected_revision: int = Field(ge=0)
    operation_id: UUID


class AssessmentReceipt(BaseModel):
    id: UUID
    class_id: UUID
    assessment_id: UUID
    attempt_id: UUID
    version_id: UUID
    version_number: int
    reason: Literal["MANUAL", "TIMEOUT"]
    submitted_at: datetime
    saved_answer_count: int
    total_question_count: int
    saved_revision: int
    result_released: bool = False
