from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class AssessmentLock(BaseModel):
    user_id: UUID
    school_id: UUID
    active_official_assessment: StrictBool
    active_assessment_id: UUID | None = None
    active_assessment_title: str | None = None


class AssessmentPolicyCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    classroom_id: UUID
    action: str = Field(min_length=1, max_length=80)


class AssessmentPolicyDecision(BaseModel):
    policy: Literal["ALLOW", "BLOCK"]
    reason: Literal[
        "UNSUPPORTED_POLICY_ACTION",
        "OFFICIAL_ASSESSMENT_IN_PROGRESS",
        "NO_OFFICIAL_ASSESSMENT_IN_PROGRESS",
    ]


class QuizImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    item: dict[str, Any]
    level: str = Field(min_length=1, max_length=100)
    generated_by: Literal["AI"]
    approved_by: UUID
    edited_after_generation: StrictBool
    provenance: dict[str, Any]
    sources: list[dict[str, Any]]


class QuizImportReceipt(BaseModel):
    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    learning_item_id: UUID


class BankCoverageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    school_id: UUID
    class_id: UUID
    limit_recent_texts: int = Field(default=200, ge=0, le=500)


class BankCoverageTopicEntry(BaseModel):
    topic: str
    type: str
    count: int


class BankRecentText(BaseModel):
    item_id: UUID
    text: str


class BankCoverageResponse(BaseModel):
    school_id: UUID
    class_id: UUID
    total_items: int
    by_type: dict[str, int]
    by_topic_type: list[BankCoverageTopicEntry]
    recent_texts: list[BankRecentText]


class ExamPaperItemImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID
    item: dict[str, Any]
    level: str = Field(min_length=1, max_length=100)
    generated_by: Literal["AI"]
    edited_after_generation: StrictBool
    provenance: dict[str, Any]
    sources: list[dict[str, Any]]
    section_key: str | None = Field(default=None, max_length=32)
    group_id: str | None = Field(default=None, max_length=100)
    cognitive_level: Literal["biet", "hieu", "van_dung"] | None = None
    topic: str = Field(default="", max_length=200)
    topic_path: str = Field(default="", max_length=255)
    points: float = Field(default=1.0, gt=0, le=9999.99)
    answer_format: Literal["text", "thpt_4char_numeric"] | None = None
    lock_option_order: StrictBool = False


class ExamPaperImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    approved_by: UUID
    target_kind: Literal["ASSESSMENT", "PRACTICE"] = "ASSESSMENT"
    title: str = Field(min_length=1, max_length=255)
    topic: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=64)
    exam_format: Literal["STANDARD", "THPT_2025", "HYBRID"] = "THPT_2025"
    paper_header: dict[str, Any] | None = None
    sections: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    question_groups: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    matrix_snapshot: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    scoring_rules: dict[str, Any] = Field(
        default_factory=lambda: {"true_false_mode": "tiered_2025"}
    )
    duration_minutes: int = Field(default=50, gt=0, le=525600)
    items: list[ExamPaperItemImport] = Field(min_length=1, max_length=100)


class ExamPaperImportReceipt(BaseModel):
    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    activity_id: UUID
    version_id: UUID
    target_kind: Literal["ASSESSMENT", "PRACTICE"]
    question_count: int
    learning_item_ids: list[UUID]
