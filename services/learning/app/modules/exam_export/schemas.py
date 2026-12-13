import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ExportArtifactKind = Literal[
    "exam_pdfs",
    "merged_exam_pdf",
    "answer_table_pdf",
    "solutions_pdf",
    "bubble_sheet_pdf",
    "matrix_pdf",
    "tex_source_zip",
]
AudienceMode = Literal["TEACHER_FULL", "STUDENT_SAFE"]
TemplateId = Literal["thpt_2025_standard"]

_FORM_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,12}$")


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateExamExportRequest(InputModel):
    form_codes: list[str] = Field(default_factory=lambda: ["101"], min_length=1, max_length=8)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    template_id: TemplateId = "thpt_2025_standard"
    audience_mode: AudienceMode = "TEACHER_FULL"
    artifacts: list[ExportArtifactKind] = Field(
        default_factory=lambda: [
            "exam_pdfs",
            "answer_table_pdf",
            "solutions_pdf",
            "tex_source_zip",
        ],
        min_length=1,
        max_length=7,
    )
    sort_by_difficulty: bool = False
    header_override: dict[str, Any] | None = None

    @field_validator("form_codes")
    @classmethod
    def valid_form_codes(cls, codes: list[str]) -> list[str]:
        cleaned = [c.strip() for c in codes]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Duplicate form_codes are not allowed")
        for code in cleaned:
            if not _FORM_CODE_RE.match(code):
                raise ValueError(f"Invalid form code: {code}")
        return cleaned

    @field_validator("artifacts")
    @classmethod
    def dedupe_artifacts(cls, values: list[ExportArtifactKind]) -> list[ExportArtifactKind]:
        seen: list[ExportArtifactKind] = []
        for item in values:
            if item not in seen:
                seen.append(item)
        return seen


class LintQuestionItem(BaseModel):
    model_config = ConfigDict(extra="allow")


class LintExamLatexRequest(InputModel):
    questions: list[dict[str, Any]] = Field(min_length=1, max_length=200)
    question_groups: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
