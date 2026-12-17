from typing import Literal, Protocol
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, StrictStr

from app.common.errors import AppError
from app.config import Settings
from app.integrations.http import legacy_service_headers, request_model, service_headers


class AssessmentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: StrictStr
    reason: StrictStr


class AssessmentLockResponse(BaseModel):
    user_id: UUID
    school_id: UUID
    active_official_assessment: bool


class QuizExportReceipt(BaseModel):
    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    learning_item_id: UUID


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


class ExamPaperImportReceipt(BaseModel):
    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    activity_id: UUID
    version_id: UUID
    target_kind: Literal["ASSESSMENT", "PRACTICE"]
    question_count: int
    learning_item_ids: list[UUID]


class LearningPort(Protocol):
    async def require_tutor_available(
        self,
        user_id: UUID,
        classroom_id: UUID,
        correlation_id: str,
        *,
        school_id: UUID | None = None,
    ) -> None: ...

    async def export_quiz_item(
        self,
        class_id: UUID,
        school_id: UUID,
        draft_id: UUID,
        approved_payload: dict,
        correlation_id: str,
    ) -> QuizExportReceipt: ...

    async def get_bank_coverage(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        limit_recent_texts: int = 200,
    ) -> BankCoverageResponse: ...

    async def export_exam_paper(
        self,
        class_id: UUID,
        school_id: UUID,
        idempotency_key: UUID,
        payload: dict,
        correlation_id: str,
    ) -> ExamPaperImportReceipt: ...


class HttpLearningClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings

    def _headers(self, correlation_id: str, *, scope: str | None = None) -> dict[str, str]:
        if self.settings.learning_mode != "http":
            raise AppError(503)
        if scope is None:
            return legacy_service_headers(self.settings.learning_service_key, correlation_id)
        return service_headers(
            self.settings,
            correlation_id,
            audience="learning",
            scope=scope,
        )

    async def require_tutor_available(
        self,
        user_id: UUID,
        classroom_id: UUID,
        correlation_id: str,
        *,
        school_id: UUID | None = None,
    ) -> None:
        if (
            self.settings.service_jwt_private_key_file is None
            and self.settings.learning_active_assessment_path
            and school_id is not None
        ):
            lock = await request_model(
                self.client,
                self.settings.learning_api_url,
                self.settings.learning_active_assessment_path,
                AssessmentLockResponse,
                method="GET",
                params={"user_id": str(user_id), "school_id": str(school_id)},
                headers=self._headers(correlation_id),
                retry_transient=True,
            )
            if lock.active_official_assessment:
                raise AppError(
                    403,
                    code="ASSESSMENT_LOCK_ACTIVE",
                    message="Trợ lý AI tạm khóa trong thời gian bạn đang làm bài kiểm tra chính thức.",
                )
            return
        decision = await request_model(
            self.client,
            self.settings.learning_api_url,
            "/internal/v1/assessment-policy/check",
            AssessmentDecision,
            method="POST",
            payload={
                "user_id": str(user_id),
                "classroom_id": str(classroom_id),
                "action": "AI_TUTOR",
            },
            headers=self._headers(
                correlation_id, scope="learning:assessment-policy:check"
            ),
            retry_transient=True,
        )
        if decision.policy == "BLOCK":
            raise AppError(
                403,
                code="ASSESSMENT_LOCK_ACTIVE",
                message="Trợ lý AI tạm khóa trong thời gian bạn đang làm bài kiểm tra chính thức.",
            )
        if decision.policy != "ALLOW" or not decision.reason:
            raise AppError(503)

    async def export_quiz_item(
        self,
        class_id: UUID,
        school_id: UUID,
        draft_id: UUID,
        approved_payload: dict,
        correlation_id: str,
    ) -> QuizExportReceipt:
        headers = self._headers(correlation_id)
        receipt = await request_model(
            self.client,
            self.settings.learning_api_url,
            self.settings.learning_quiz_export_path,
            QuizExportReceipt,
            headers={**headers, "Idempotency-Key": str(draft_id)},
            method="POST",
            payload={
                **approved_payload,
                "class_id": str(class_id),
                "school_id": str(school_id),
                "idempotency_key": str(draft_id),
            },
            expected_statuses=(200, 201),
            preserve_statuses=(400, 403, 404, 409, 422),
        )
        if (receipt.class_id, receipt.school_id, receipt.idempotency_key) != (
            class_id,
            school_id,
            draft_id,
        ):
            raise AppError(503)
        return receipt

    async def get_bank_coverage(
        self,
        class_id: UUID,
        school_id: UUID,
        correlation_id: str,
        *,
        limit_recent_texts: int = 200,
    ) -> BankCoverageResponse:
        if type(limit_recent_texts) is not int or not 0 <= limit_recent_texts <= 500:
            raise AppError(422)
        coverage = await request_model(
            self.client,
            self.settings.learning_api_url,
            self.settings.learning_bank_coverage_path,
            BankCoverageResponse,
            headers=self._headers(correlation_id),
            method="POST",
            payload={
                "school_id": str(school_id),
                "class_id": str(class_id),
                "limit_recent_texts": limit_recent_texts,
            },
        )
        if (coverage.class_id, coverage.school_id) != (class_id, school_id):
            raise AppError(503)
        return coverage

    async def export_exam_paper(
        self,
        class_id: UUID,
        school_id: UUID,
        idempotency_key: UUID,
        payload: dict,
        correlation_id: str,
    ) -> ExamPaperImportReceipt:
        headers = self._headers(correlation_id)
        receipt = await request_model(
            self.client,
            self.settings.learning_api_url,
            self.settings.learning_exam_paper_import_path,
            ExamPaperImportReceipt,
            headers={**headers, "Idempotency-Key": str(idempotency_key)},
            method="POST",
            payload={
                **payload,
                "class_id": str(class_id),
                "school_id": str(school_id),
                "idempotency_key": str(idempotency_key),
            },
            expected_statuses=(200, 201),
            preserve_statuses=(400, 403, 404, 409, 422),
        )
        if (receipt.class_id, receipt.school_id, receipt.idempotency_key) != (
            class_id,
            school_id,
            idempotency_key,
        ):
            raise AppError(503)
        return receipt
