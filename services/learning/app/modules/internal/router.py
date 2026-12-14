from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.common.auth import (
    require_service_jwt,
    verify_analytics_service_key,
    verify_internal_service_key,
)
from app.common.pagination import Pagination, get_pagination
from app.common.routes import DbSession, check_operation_header
from app.integrations.document_client import optional_grants
from app.modules.assessment import service as assessment
from app.modules.bank import service as bank
from app.modules.grading import service as grading
from app.modules.internal.schemas import (
    AssessmentLock,
    AssessmentPolicyCheck,
    AssessmentPolicyDecision,
    BankCoverageRequest,
    BankCoverageResponse,
    ExamPaperImportReceipt,
    ExamPaperImportRequest,
    QuizImportReceipt,
    QuizImportRequest,
)

router = APIRouter(prefix="/internal/v1", tags=["Internal"])


@router.get("/assessment-lock", dependencies=[Depends(verify_internal_service_key)])
def assessment_lock(user_id: UUID, school_id: UUID, session: DbSession) -> AssessmentLock:
    info = assessment.active_lock_info(session, user_id, school_id)
    return AssessmentLock(
        user_id=user_id,
        school_id=school_id,
        active_official_assessment=info is not None,
        active_assessment_id=info["assessment_id"] if info else None,
        active_assessment_title=(info["title"] or None) if info else None,
    )


@router.post(
    "/assessment-policy/check",
    response_model=AssessmentPolicyDecision,
    dependencies=[Depends(require_service_jwt(scopes={"learning:assessment-policy:check"}, callers={"ai"}))],
)
def assessment_policy_check(
    body: AssessmentPolicyCheck,
    session: DbSession,
) -> AssessmentPolicyDecision:
    if body.action != "AI_TUTOR":
        return AssessmentPolicyDecision(policy="BLOCK", reason="UNSUPPORTED_POLICY_ACTION")
    blocked = assessment.ai_tutor_blocked_by_assessment(
        session,
        body.user_id,
        body.classroom_id,
    )
    if blocked:
        return AssessmentPolicyDecision(
            policy="BLOCK", reason="OFFICIAL_ASSESSMENT_IN_PROGRESS"
        )
    return AssessmentPolicyDecision(
        policy="ALLOW", reason="NO_OFFICIAL_ASSESSMENT_IN_PROGRESS"
    )


@router.post(
    "/quiz-items/import",
    status_code=201,
    responses={200: {"model": QuizImportReceipt}},
    dependencies=[Depends(verify_internal_service_key)],
)
async def quiz_import(
    body: QuizImportRequest,
    request: Request,
    response: Response,
    session: DbSession,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> QuizImportReceipt:
    check_operation_header(idempotency_key, body.idempotency_key)
    payload = body.model_dump(mode="json")
    grants = await optional_grants(
        request.app.state.document,
        body.class_id,
        body.school_id,
        request.state.correlation_id,
        owner_user_id=body.approved_by,
    )
    if grants is not None and payload.get("sources"):
        by_source = {g.source_id: g for g in grants.grants}
        for src in payload["sources"]:
            if isinstance(src, dict):
                matched = by_source.get(src.get("source_id"))
                if matched is not None:
                    src["document_id"] = src.get("document_id") or str(matched.document_id)
                    src["document_version_id"] = src.get("document_version_id") or str(
                        matched.document_version_id
                    )
                    src["access_scope"] = matched.access_scope
    item_id, created = bank.import_quiz_item(
        session,
        body.class_id,
        body.school_id,
        idempotency_key,
        body.approved_by,
        payload,
    )
    if not created:
        response.status_code = 200
    return QuizImportReceipt(
        class_id=body.class_id,
        school_id=body.school_id,
        idempotency_key=idempotency_key,
        learning_item_id=item_id,
    )


@router.post(
    "/bank/coverage",
    dependencies=[Depends(verify_internal_service_key)],
)
def bank_coverage(body: BankCoverageRequest, session: DbSession) -> BankCoverageResponse:
    summary = bank.get_bank_coverage(
        session,
        body.school_id,
        body.class_id,
        limit_recent_texts=body.limit_recent_texts,
    )
    return BankCoverageResponse.model_validate(summary)


@router.post(
    "/exam-papers/import",
    status_code=201,
    responses={200: {"model": ExamPaperImportReceipt}},
    dependencies=[Depends(verify_internal_service_key)],
)
async def exam_paper_import(
    body: ExamPaperImportRequest,
    request: Request,
    response: Response,
    session: DbSession,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> ExamPaperImportReceipt:
    check_operation_header(idempotency_key, body.idempotency_key)
    payload = body.model_dump(mode="json")
    grants = await optional_grants(
        request.app.state.document,
        body.class_id,
        body.school_id,
        request.state.correlation_id,
        owner_user_id=body.approved_by,
    )
    if grants is not None:
        by_source = {g.source_id: g for g in grants.grants}
        for item in payload.get("items") or []:
            for src in item.get("sources") or []:
                if isinstance(src, dict):
                    matched = by_source.get(src.get("source_id"))
                    if matched is not None:
                        src["document_id"] = src.get("document_id") or str(matched.document_id)
                        src["document_version_id"] = src.get("document_version_id") or str(
                            matched.document_version_id
                        )
                        if matched.title and not (src.get("documentTitle") or src.get("title")):
                            src["documentTitle"] = matched.title
                        src["access_scope"] = matched.access_scope
    receipt, created = bank.import_exam_paper(
        session,
        body.class_id,
        body.school_id,
        idempotency_key,
        body.approved_by,
        payload,
    )
    if not created:
        response.status_code = 200
    return ExamPaperImportReceipt.model_validate(receipt)


@router.get(
    "/classes/{class_id}/grades/confirmed", dependencies=[Depends(verify_analytics_service_key)]
)
def confirmed_grades(
    class_id: UUID,
    school_id: UUID,
    session: DbSession,
    pagination: Annotated[Pagination, Depends(get_pagination)],
    since_version: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    return grading.confirmed_grades(session, school_id, class_id, since_version, pagination)
