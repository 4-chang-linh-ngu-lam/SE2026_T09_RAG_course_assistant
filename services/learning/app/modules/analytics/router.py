from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.common.access import require_own_history
from app.common.auth import AuthenticatedActor
from app.common.errors import AppError
from app.common.routes import Actor, DbSession, access_args, school_scope
from app.integrations.core_client import ClassAction
from app.modules.analytics import service

router = APIRouter(prefix="/api/v1", tags=["Analytics"])


async def _analytics_class(request: Request, actor: AuthenticatedActor, class_id: UUID):
    decision = await request.app.state.core.check_access(
        class_id, actor.user, ClassAction.ANALYTICS_VIEW, request.state.correlation_id
    )
    if not decision.allowed:
        raise AppError(404 if decision.class_status is None else 403)
    if decision.school_id != school_scope(actor):
        raise AppError(503)
    return decision


async def _active_roster(request: Request, actor: AuthenticatedActor, class_id: UUID):
    members = await request.app.state.core.list_class_members(
        class_id, actor.user, actor.token, request.state.correlation_id
    )
    return [member for member in members if member.status == "ACTIVE"]


@router.get("/classes/{class_id}/analytics")
async def class_analytics(
    class_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
    from_at: Annotated[datetime | None, Query()] = None,
    as_of: Annotated[datetime | None, Query()] = None,
) -> dict:
    if "LECTURER" not in actor.user.roles:
        raise AppError(403)
    decision = await _analytics_class(request, actor, class_id)
    if decision.teaching_role is None:
        raise AppError(403)
    members = await _active_roster(request, actor, class_id)
    return service.class_analytics(
        session,
        school_id=decision.school_id,
        class_id=class_id,
        members=members,
        from_at=from_at,
        as_of=as_of,
    )


@router.get("/classes/{class_id}/analytics/students/{student_id}")
async def class_student_analytics(
    class_id: UUID,
    student_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
    from_at: Annotated[datetime | None, Query()] = None,
    as_of: Annotated[datetime | None, Query()] = None,
) -> dict:
    if "LECTURER" not in actor.user.roles:
        raise AppError(403)
    decision = await _analytics_class(request, actor, class_id)
    if decision.teaching_role is None:
        raise AppError(403)
    member = next(
        (member for member in await _active_roster(request, actor, class_id) if member.student_id == student_id),
        None,
    )
    if member is None:
        raise AppError(403)
    result = service.student_analytics(
        session,
        school_id=decision.school_id,
        class_id=class_id,
        student_id=student_id,
        from_at=from_at,
        as_of=as_of,
    )
    result["student_name"] = member.student_display_name or "Học sinh"
    return result


@router.get("/classes/{class_id}/analytics/me")
async def my_analytics(
    class_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
    from_at: Annotated[datetime | None, Query()] = None,
    as_of: Annotated[datetime | None, Query()] = None,
) -> dict:
    decision = await require_own_history(*access_args(request, actor, class_id))
    return service.student_analytics(
        session,
        school_id=decision.school_id,
        class_id=class_id,
        student_id=actor.user.id,
        from_at=from_at,
        as_of=as_of,
    )


@router.get("/classes/{class_id}/recommendations/me")
async def my_recommendations(
    class_id: UUID,
    request: Request,
    actor: Actor,
    session: DbSession,
    as_of: Annotated[datetime | None, Query()] = None,
) -> dict:
    decision = await require_own_history(*access_args(request, actor, class_id))
    return service.recommendations(
        session,
        school_id=decision.school_id,
        class_id=class_id,
        student_id=actor.user.id,
        as_of=as_of,
    )


@router.get("/analytics/school")
async def admin_school_analytics(
    request: Request,
    actor: Actor,
    session: DbSession,
) -> dict:
    if "ADMIN" not in actor.user.roles:
        raise AppError(403)
    school_id = school_scope(actor)
    classes = await request.app.state.core.list_classes(
        actor.user, actor.token, request.state.correlation_id
    )
    class_ids = [
        item.id for item in classes if item.school_id == school_id and item.status == "ACTIVE"
    ]
    return service.school_analytics(session, school_id=school_id, class_ids=class_ids)
