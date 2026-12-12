from typing import Protocol
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, StrictStr

from app.common.errors import AppError
from app.config import Settings
from app.integrations.http import request_model, service_headers


class AssessmentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: StrictStr
    reason: StrictStr


class QuizExportReceipt(BaseModel):
    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    learning_item_id: UUID


class LearningPort(Protocol):
    async def require_tutor_available(
        self, user_id: UUID, classroom_id: UUID, correlation_id: str
    ) -> None: ...

    async def export_quiz_item(
        self,
        class_id: UUID,
        school_id: UUID,
        draft_id: UUID,
        approved_payload: dict,
        correlation_id: str,
    ) -> QuizExportReceipt: ...


class HttpLearningClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings

    def _headers(self, correlation_id: str, scope: str) -> dict[str, str]:
        if self.settings.learning_mode != "http":
            raise AppError(503)
        return service_headers(
            self.settings,
            correlation_id,
            audience="learning",
            scope=scope,
        )

    async def require_tutor_available(
        self, user_id: UUID, classroom_id: UUID, correlation_id: str
    ) -> None:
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
            headers=self._headers(correlation_id, "learning:assessment-policy:check"),
        )
        if decision.policy == "BLOCK":
            raise AppError(403)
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
        # Learning owns durable generation jobs and official publication; the legacy
        # quiz-export contract is intentionally unavailable until that job API exists.
        raise AppError(503)
