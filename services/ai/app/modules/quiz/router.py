from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Path, Query
from fastapi.concurrency import run_in_threadpool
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
from rag.serving.cache_quota import QuotaExceededError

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
VisualMode = Literal["auto", "prefer", "required", "off"]
JobMode = Literal["QUICK_QUIZ", "THPT_EXAM"]
_EXERCISE_ITEM_TYPES = ("single_choice", "short_answer", "short_essay")
# Matrix fields only emitted when set, so legacy specs and proposals keep their shape.
_OPTIONAL_CELL_FIELDS = ("section_key", "points", "answer_format", "visual_mode")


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
    visual_mode: VisualMode | None = None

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


VisualKind = Literal["variation_table", "function_plot", "chem_structure"]
VisualPlacement = Literal["stem", "option", "solution"]
_VISUAL_BUILDERS: dict[str, str] = {
    "variation_table": "build_variation_table_block",
    "function_plot": "build_function_plot_block",
    "chem_structure": "build_chem_structure_block",
}
_MATH_CLASSES: tuple[dict[str, str], ...] = (
    {"id": "poly3", "label": "Hàm bậc 3", "example": "x^3 - 3*x + 2"},
    {"id": "poly4_even", "label": "Hàm bậc 4 trùng phương", "example": "x^4 - 2*x^2 + 1"},
    {"id": "rat_11", "label": "Hàm phân thức bậc 1/1", "example": "(2*x + 1)/(x - 1)"},
    {"id": "rat_21", "label": "Hàm phân thức bậc 2/1", "example": "(x^2 + 1)/(x - 1)"},
)
_VISUAL_ENGINE_UNAVAILABLE = "Bộ dựng hình minh họa hiện chưa sẵn sàng."
_VISUAL_SPEC_FALLBACK = (
    "Đặc tả hình minh họa không hợp lệ. Vui lòng kiểm tra lại biểu thức hoặc cấu trúc hóa học."
)
_SMILES_SYNTAX = "SMILES không hợp lệ. Hãy kiểm tra dấu ngoặc và chỉ số vòng."
_FUNCTION_CLASS_HINT = "Chọn một trong các lớp poly3, poly4_even, rat_11, rat_21."
_DICT_OR_SMILES = "Cần cung cấp dict_id hoặc SMILES của chất."
_MATH_SPEC_MISSING = "Đặc tả thiếu mục function (gồm class và expr)."
_EXPONENT_RANGE = "Số mũ phải là số nguyên từ 0 đến 4."
# Engine error code (text before the first ":") -> teacher-facing Vietnamese message.
_VISUAL_ERROR_MESSAGES: dict[str, str] = {
    "math_expr_degree_exceeded": (
        "Biểu thức quá phức tạp, bậc vượt giới hạn cho phép. "
        "Chỉ hỗ trợ đa thức bậc tối đa 4 và phân thức bậc 1/1 hoặc 2/1."
    ),
    "math_expr_ast_too_large": "Biểu thức có quá nhiều thành phần. Hãy rút gọn biểu thức.",
    "math_expr_invalid_chars": (
        "Biểu thức chỉ được chứa số, biến x, các phép + - * / ^, dấu chấm và dấu ngoặc "
        "(tối đa 120 ký tự)."
    ),
    "math_expr_syntax": "Biểu thức sai cú pháp. Hãy kiểm tra dấu ngoặc và các phép toán.",
    "math_expr_coeff_out_of_range": "Hệ số quá lớn (tối đa 20 theo giá trị tuyệt đối).",
    "math_expr_pow_out_of_range": _EXPONENT_RANGE,
    "math_expr_pow_exponent_must_be_int": _EXPONENT_RANGE,
    "math_expr_div_zero": "Biểu thức chia cho 0.",
    "math_expr_zero_denominator": "Mẫu thức của biểu thức bằng 0.",
    "invalid_poly3": "Biểu thức không phải hàm bậc 3 dạng ax^3 + bx^2 + cx + d với a khác 0.",
    "invalid_poly4_even": (
        "Biểu thức không phải hàm bậc 4 trùng phương dạng ax^4 + bx^2 + c với a khác 0."
    ),
    "invalid_poly4_even_odd_terms": "Hàm bậc 4 trùng phương không được chứa hạng tử x^3 và x.",
    "invalid_rat_11": "Biểu thức không phải hàm phân thức bậc 1/1 dạng (ax + b)/(cx + d).",
    "invalid_rat_21": "Biểu thức không phải hàm phân thức bậc 2/1 dạng (ax^2 + bx + c)/(dx + e).",
    "degenerate_rat_11": "Phân thức rút gọn được thành đa thức nên không thuộc lớp hàm bậc 1/1.",
    "degenerate_rat_21": "Phân thức chia hết nên không thuộc lớp hàm bậc 2/1.",
    "invalid_math_spec": _MATH_SPEC_MISSING,
    "invalid_math_spec_function": _MATH_SPEC_MISSING,
    "invalid_function_class": f"Lớp hàm số không hợp lệ. {_FUNCTION_CLASS_HINT}",
    "unsupported_function_class": f"Lớp hàm số không được hỗ trợ. {_FUNCTION_CLASS_HINT}",
    "chem_valence_exceeded": (
        "Cấu trúc vượt quá hóa trị cho phép của một nguyên tử. Hãy kiểm tra lại SMILES."
    ),
    "chem_formula_mismatch": "Công thức phân tử mong đợi không khớp với cấu trúc đã dựng.",
    "chem_spec_percent_ring_forbidden": "SMILES không được dùng ký hiệu vòng dạng %nn.",
    "unsupported_complex_ring_layout": (
        "Chưa hỗ trợ dựng cấu trúc nhiều vòng hoặc vòng ghép. Hãy chọn chất trong từ điển."
    ),
    "unknown_chem_dict_id": "Mã chất trong từ điển (dict_id) không tồn tại.",
    "chem_spec_missing_smiles_or_dict_id": _DICT_OR_SMILES,
    "invalid_chem_spec_identifier": _DICT_OR_SMILES,
    "invalid_chem_smiles_length": "SMILES rỗng hoặc dài quá 120 ký tự.",
    "unsupported_chem_smiles_feature": (
        "SMILES chứa ký hiệu chưa được hỗ trợ (vòng dạng %nn, đồng phân lập thể, hỗn hợp)."
    ),
    "unsupported_chem_element": "SMILES chứa nguyên tố chưa được hỗ trợ.",
    "too_many_chem_atoms": "Cấu trúc có quá nhiều nguyên tử (tối đa 40).",
    "too_many_chem_bonds": "Cấu trúc có quá nhiều liên kết (tối đa 60).",
    "invalid_visual_block_id": (
        "Mã khối (block_id) chỉ gồm chữ, số và các ký tự _ . : - (tối đa 64 ký tự)."
    ),
}
_VISUAL_ERROR_PREFIX_MESSAGES: tuple[tuple[str, str], ...] = (
    ("manual_arrow_value_conflict", (
        "Bảng biến thiên mâu thuẫn: trên khoảng có dấu + giá trị phải tăng, trên khoảng có dấu − "
        "giá trị phải giảm."
    )),
    ("manual_xs_not_increasing", "Các giá trị x trong bảng phải tăng dần từ trái sang phải."),
    ("manual_infinity_inside", "Chỉ cột đầu được là -∞ và chỉ cột cuối được là +∞."),
    ("manual_sign_change_without_mark", (
        "Đạo hàm đổi dấu tại một cột chưa đánh dấu: chọn \"0\" (đạo hàm bằng 0) hoặc "
        "\"||\" (không xác định) cho cột đó."
    )),
    ("manual_mark_at_border", "Cột đầu và cột cuối không đánh dấu 0 hay ||."),
    ("manual_infinite_value_needs_d", (
        "Giá trị vô cực tại một x hữu hạn là tiệm cận đứng: đánh dấu cột đó là || và nhập giới hạn "
        "hai bên."
    )),
    ("manual_sign_table_has_values", "Bảng xét dấu đạo hàm không có hàng giá trị của hàm số."),
    ("invalid_manual_jump", "Cột || cần đủ giới hạn bên trái và bên phải."),
    ("invalid_manual_value", "Giá trị trong bảng chỉ gồm số nguyên, số thập phân, phân số a/b, -inf hoặc +inf."),
    ("invalid_manual", "Bảng nhập tay chưa đủ cột hoặc sai số ô (2–9 cột)."),
    ("invalid_variation_rows", "Kiểu bảng không hợp lệ."),
    ("invalid_variation_fn", "Tên hàm chỉ được là y, f hoặc g."),
    ("variation_spec_function_and_manual", "Chỉ chọn một: dựng từ biểu thức hoặc nhập tay bảng."),
    (
        "invalid_plot_view_window",
        (
            "Khung nhìn không hợp lệ: cần x0 < x1, y0 < y1 (mỗi chiều rộng tối thiểu 1), "
            "|x| ≤ 50 và |y| ≤ 500."
        ),
    ),
    ("invalid_plot_view", "Tùy chọn hiển thị đồ thị không hợp lệ."),
    ("variants_need_function", "Chỉ tạo được phương án nhiễu cho hình dựng từ biểu thức hàm số."),
    ("non_canonical_plot_view", "Tùy chọn hiển thị đồ thị không hợp lệ."),
    ("math_expr_", "Biểu thức toán không hợp lệ. Chỉ dùng biến x, số, + - * / ^ và dấu ngoặc."),
    ("invalid_smiles_", _SMILES_SYNTAX),
    ("unbalanced_smiles_", _SMILES_SYNTAX),
    ("unclosed_smiles_", _SMILES_SYNTAX),
    ("invalid_chem_smiles_", "SMILES chứa ký tự không hợp lệ."),
)


class VisualBlockBuildRequest(QuizInput):
    kind: VisualKind
    spec: dict[str, Any]
    placement: VisualPlacement = "stem"
    caption: str = Field(default="", max_length=300)
    alt: str = Field(default="", max_length=400)
    block_id: str | None = Field(default=None, max_length=64)


class VisualVariantsRequest(QuizInput):
    kind: Literal["variation_table", "function_plot"]
    spec: dict[str, Any]
    count: int = Field(default=3, ge=1, le=4)


class MathClassView(BaseModel):
    id: str
    label: str
    example: str


class ChemCompoundView(BaseModel):
    dict_id: str
    name: str
    formula: str
    smiles: str


class VisualBlockCatalogView(BaseModel):
    math_classes: list[MathClassView]
    chem_compounds: list[ChemCompoundView]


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
                if not (
                    (key in _OPTIONAL_CELL_FIELDS and value is None)
                    or (key == "visual_mode" and value == "auto")
                )
            }
            for row in data["matrix"]
        ]
    return {**data, "class_id": str(class_id), "grade": grade}


def _visual_spec_error(exc: Exception) -> AppError:
    """Map an engine error code to a clean Vietnamese 422 that never echoes engine internals."""
    code = str(exc).split(":", 1)[0].strip()
    message = _VISUAL_ERROR_MESSAGES.get(code)
    if message is None:
        message = next(
            (text for prefix, text in _VISUAL_ERROR_PREFIX_MESSAGES if code.startswith(prefix)),
            _VISUAL_SPEC_FALLBACK,
        )
    return AppError(422, code="INVALID_VISUAL_SPEC", message=message)


def _visual_engine_unavailable() -> AppError:
    return AppError(503, code="VISUAL_ENGINE_UNAVAILABLE", message=_VISUAL_ENGINE_UNAVAILABLE)


async def _build_visual_block(body: VisualBlockBuildRequest) -> dict[str, Any]:
    # rag.visual resolves the SymPy-backed builders lazily; keeping both the import and the
    # attribute lookup here means a missing engine maps to 503 and startup never loads sympy.
    try:
        from rag import visual

        builder = getattr(visual, _VISUAL_BUILDERS[body.kind])
    except ImportError as exc:
        raise _visual_engine_unavailable() from exc
    block_id = (body.block_id or "").strip() or f"blk_{body.kind[:3]}_{uuid4().hex[:8]}"
    try:
        return await run_in_threadpool(
            builder,
            body.spec,
            block_id=block_id,
            caption=body.caption,
            origin="teacher",
            placement=body.placement,
            alt=body.alt,
        )
    except ImportError as exc:
        raise _visual_engine_unavailable() from exc
    except (ValueError, TypeError, ArithmeticError, NotImplementedError) as exc:
        raise _visual_spec_error(exc) from None


def _variant_blocks(kind: str, spec: dict[str, Any], count: int) -> list[dict[str, Any]]:
    from rag import visual

    if not isinstance(spec, dict) or not isinstance(spec.get("function"), dict) or "manual" in spec:
        raise ValueError("variants_need_function")
    builder = getattr(visual, _VISUAL_BUILDERS[kind])
    extra = {k: v for k, v in spec.items() if k != "function"}  # view / rows / fn carry over
    out = []
    for variant in visual.function_variants(spec["function"], count=count):
        block = builder(
            {**extra, "function": variant["function"]},
            block_id=f"blk_{kind[:3]}_{uuid4().hex[:8]}",
            origin="teacher",
            placement="option",
        )
        out.append({"label": variant["label"], "block": block})
    return out


@router.post("/quiz/visual-blocks/variants")
async def visual_block_variants(
    class_id: UUID, body: VisualVariantsRequest, user: Actor, api: ApiServices
) -> dict[str, Any]:
    """Engine-made distractor figures (``-f(x)``, ``f(-x)``, ``f(x) ± 2``…) of a function figure,
    for "which graph / table is f's?" items; the teacher binds each one to an option."""
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    try:
        from rag import visual  # noqa: F401  (503 when the engine is missing)
    except ImportError as exc:
        raise _visual_engine_unavailable() from exc
    try:
        variants = await run_in_threadpool(_variant_blocks, body.kind, body.spec, body.count)
    except ImportError as exc:
        raise _visual_engine_unavailable() from exc
    except (ValueError, TypeError, ArithmeticError, NotImplementedError) as exc:
        raise _visual_spec_error(exc) from None
    return {"variants": variants}


@router.get("/quiz/sources")
async def sources(class_id: UUID, user: Actor, api: ApiServices) -> list[QuizSourceView]:
    rows = await list_sources(api.core, api.document, user, class_id, api.correlation_id)
    return [QuizSourceView.model_validate(row) for row in rows]


@router.get("/quiz/presets")
async def presets(class_id: UUID, user: Actor, api: ApiServices) -> list[dict[str, Any]]:
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    return list_presets()


@router.get("/quiz/visual-blocks/catalog")
async def visual_block_catalog(
    class_id: UUID, user: Actor, api: ApiServices
) -> VisualBlockCatalogView:
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    try:
        from rag.visual import CHEM_DICTIONARY
    except ImportError as exc:
        raise _visual_engine_unavailable() from exc

    compounds = sorted(
        (
            ChemCompoundView(
                dict_id=dict_id,
                name=entry["name"],
                formula=entry["formula"],
                smiles=entry["smiles"],
            )
            for dict_id, entry in CHEM_DICTIONARY.items()
        ),
        key=lambda compound: compound.name.lower(),
    )
    return VisualBlockCatalogView(
        math_classes=[MathClassView(**item) for item in _MATH_CLASSES],
        chem_compounds=compounds,
    )


@router.post("/quiz/visual-blocks/build")
async def build_visual_block(
    class_id: UUID, body: VisualBlockBuildRequest, user: Actor, api: ApiServices
) -> dict[str, Any]:
    await require_active_teacher(api.core, user, class_id, api.correlation_id)
    return await _build_visual_block(body)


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
    return [
        MatrixCell.model_validate(
            {
                "section": list(row.section) if isinstance(row.section, tuple) else row.section,
                "type": row.type,
                "level": row.level,
                "count": row.count,
                "source": row.source,
                "section_key": row.section_key,
                "points": row.points,
                "answer_format": row.answer_format,
                "visual_mode": None if row.visual_mode == "auto" else row.visual_mode,
            }
        )
        for row in proposed
    ]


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


async def _enforce_quiz_quota(api: ApiServices, class_id: UUID, user_id: UUID) -> None:
    """Apply the shared Redis/in-memory rate limiter to expensive quiz generation calls."""
    limiter = (
        api.runtime.quota_limiter()
        if callable(getattr(api.runtime, "quota_limiter", None))
        else None
    )
    if limiter is None:
        return
    runtime_metrics = getattr(api.runtime, "metrics", None)
    try:
        await run_in_threadpool(limiter.check_and_consume, str(class_id), str(user_id))
    except QuotaExceededError as exc:
        if hasattr(runtime_metrics, "record_quota"):
            runtime_metrics.record_quota("rejected")
        raise AppError(
            429, headers={"Retry-After": str(exc.retry_after_seconds)}
        ) from None
    if hasattr(runtime_metrics, "record_quota"):
        runtime_metrics.record_quota("allowed")


@router.post("/quiz/jobs", status_code=202)
async def submit_job(
    class_id: UUID,
    body: QuizJobRequest,
    background: BackgroundTasks,
    user: Actor,
    credentials: Credentials,
    api: ApiServices,
) -> JobCreated:
    await _enforce_quiz_quota(api, class_id, user.id)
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
    await _enforce_quiz_quota(api, class_id, user.id)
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
    await _enforce_quiz_quota(api, class_id, user.id)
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
