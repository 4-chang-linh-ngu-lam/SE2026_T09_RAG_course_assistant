from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from notification_service.auth import require_user
from notification_service.contracts import (
    ALL_EVENT_TYPES,
    NotificationPage,
    NotificationResponse,
    PreferenceInput,
    PreferenceList,
    PreferenceResponse,
)
from notification_service.cursor import decode_cursor, encode_cursor
from notification_service.db import get_db, transaction
from notification_service.models import Notification
from notification_service.models import NotificationPreference as PreferenceModel

router = APIRouter(prefix="/api/v1")
User = Depends(require_user)
DB = Depends(get_db)


@router.get("/notifications", response_model=NotificationPage)
def list_notifications(
    user=User,
    session: Session = DB,
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
):
    cursor_position = None
    if cursor:
        try:
            cursor_position = decode_cursor(cursor, user.sub)
        except ValueError:
            raise HTTPException(400, "INVALID_CURSOR") from None
    conditions = [Notification.recipient_id == user.sub, Notification.deleted_at.is_(None)]
    if cursor_position:
        created_at, item_id = cursor_position
        conditions.append(
            or_(
                Notification.created_at < created_at,
                and_(Notification.created_at == created_at, Notification.id < item_id),
            )
        )
    rows = list(
        session.scalars(
            select(Notification)
            .where(*conditions)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit + 1)
        )
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    unread = (
        session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.recipient_id == user.sub,
                Notification.deleted_at.is_(None),
                Notification.read_at.is_(None),
            )
        )
        or 0
    )
    return NotificationPage(
        items=[NotificationResponse.model_validate(row) for row in items],
        unread_count=unread,
        next_cursor=encode_cursor(user.sub, items[-1].created_at, items[-1].id)
        if has_more and items
        else None,
    )


@router.get("/notifications/unread-count")
def unread_count(user=User, session: Session = DB):
    count = (
        session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.recipient_id == user.sub,
                Notification.read_at.is_(None),
                Notification.deleted_at.is_(None),
            )
        )
        or 0
    )
    return {"unread_count": count}


@router.patch("/notifications/{notification_id}/read", response_model=NotificationResponse)
def mark_read(notification_id: UUID, user=User, session: Session = DB):
    now = datetime.now(UTC)
    with transaction(session):
        row = session.scalar(
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.recipient_id == user.sub,
                Notification.deleted_at.is_(None),
            )
            .values(read_at=func.coalesce(Notification.read_at, now))
            .returning(Notification)
        )
        if row is None:
            raise HTTPException(404, "NOT_FOUND")
    return NotificationResponse.model_validate(row)


@router.post("/notifications/read-all", status_code=204)
def read_all(user=User, session: Session = DB):
    now = datetime.now(UTC)
    with transaction(session):
        session.execute(
            update(Notification)
            .where(
                Notification.recipient_id == user.sub,
                Notification.read_at.is_(None),
                Notification.deleted_at.is_(None),
            )
            .values(read_at=now)
        )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.delete("/notifications/{notification_id}", status_code=204)
def delete_notification(notification_id: UUID, user=User, session: Session = DB):
    with transaction(session):
        row = session.scalar(
            select(Notification)
            .where(
                Notification.id == notification_id,
                Notification.recipient_id == user.sub,
            )
            .with_for_update()
        )
        if row is None:
            raise HTTPException(404, "NOT_FOUND")
        if row.deleted_at is None:
            row.deleted_at = datetime.now(UTC)
            row.read_at = row.read_at or row.deleted_at
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/notification-preferences", response_model=PreferenceList)
def get_preferences(user=User, session: Session = DB):
    current = {
        row.event_type: row.enabled
        for row in session.scalars(
            select(PreferenceModel).where(PreferenceModel.user_id == user.sub)
        )
    }
    return PreferenceList(
        items=[
            PreferenceResponse(event_type=event_type, enabled=current.get(event_type, True))
            for event_type in sorted(ALL_EVENT_TYPES)
        ]
    )


@router.put("/notification-preferences", response_model=PreferenceResponse)
def put_preference(body: PreferenceInput, user=User, session: Session = DB):
    if body.event_type not in ALL_EVENT_TYPES:
        raise HTTPException(422, "INVALID_EVENT_TYPE")
    # Mandatory/optional event policy is unresolved; fail closed on disabling.
    if not body.enabled:
        raise HTTPException(409, "PREFERENCE_POLICY_UNRESOLVED")
    with transaction(session):
        row = session.scalar(
            select(PreferenceModel)
            .where(
                PreferenceModel.user_id == user.sub,
                PreferenceModel.event_type == body.event_type,
            )
            .with_for_update()
        )
        if row is None:
            row = PreferenceModel(user_id=user.sub, event_type=body.event_type, enabled=True)
            session.add(row)
        else:
            row.enabled = True
            row.updated_at = datetime.now(UTC)
    return PreferenceResponse(event_type=body.event_type, enabled=True)
