from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Request, Response

from app.common.access import require_active_teacher, require_class_teacher_read
from app.common.routes import Actor, DbSession, access_args, get_grants, school_scope
from app.modules.exam_export import service
from app.modules.exam_export.schemas import CreateExamExportRequest, LintExamLatexRequest

router = APIRouter(prefix="/api/v1/classes/{class_id}", tags=["Exam Export"])


@router.post("/activities/{activity_id}/versions/{version_id}/exports", status_code=201)
async def create_export(
    class_id: UUID,
    activity_id: UUID,
    version_id: UUID,
    body: CreateExamExportRequest,
    request: Request,
    actor: Actor,
    session: DbSession,
) -> dict:
    await require_active_teacher(*access_args(request, actor, class_id))
    school_id = school_scope(actor)
    # Rule B7 fail-closed: NEVER request TEACHER_LIBRARY grants for student-safe exports.
    student_safe = body.audience_mode == "STUDENT_SAFE"
    grants = await get_grants(request, class_id, school_id)
    # Teacher prints may show figures of the teacher's own library (never student-safe ones).
    figure_grants = (
        grants
        if student_safe
        else await get_grants(request, class_id, school_id, owner_user_id=actor.user.id)
    )
    scope = (school_id, class_id, activity_id)
    blob_store = request.app.state.blob_store
    figures = await service.prepare_export_figures(
        session,
        scope,
        version_id,
        grants=figure_grants,
        include_library=not student_safe,
        document=request.app.state.document,
        blob_store=blob_store,
        correlation_id=request.state.correlation_id,
    )
    try:
        return service.create_export_job(
            session,
            scope,
            version_id,
            actor.user,
            body,
            grants=grants if student_safe else None,
            correlation_id=request.state.correlation_id,
            figures=figures,
        )
    except BaseException:
        service.discard_export_figures(blob_store, figures)
        raise


@router.get("/activities/{activity_id}/versions/{version_id}/exports")
async def list_exports(
    class_id: UUID,
    activity_id: UUID,
    version_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
) -> dict:
    await require_class_teacher_read(*access_args(request, actor, class_id))
    school_id = school_scope(actor)
    items = service.list_export_jobs(session, (school_id, class_id, activity_id), version_id)
    return {"items": items}


@router.get("/exam-exports/{export_id}")
async def read_export(
    class_id: UUID,
    export_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
) -> dict:
    await require_class_teacher_read(*access_args(request, actor, class_id))
    return service.get_export_job(session, school_scope(actor), class_id, export_id)


@router.get("/exam-exports/{export_id}/files/{file_id}")
async def download_export(
    class_id: UUID,
    export_id: UUID,
    file_id: str,
    request: Request,
    actor: Actor,
    session: DbSession,
) -> Response:
    await require_class_teacher_read(*access_args(request, actor, class_id))
    content, filename, mime_type = service.download_export_file(
        session,
        request.app.state.blob_store,
        school_scope(actor),
        class_id,
        export_id,
        file_id,
    )
    return Response(
        content,
        media_type=mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/exam-exports/lint")
async def lint_exam(
    class_id: UUID,
    body: LintExamLatexRequest,
    request: Request,
    actor: Actor,
) -> dict:
    await require_active_teacher(*access_args(request, actor, class_id))
    return service.lint_exam_latex_payload(body.questions, body.question_groups)
