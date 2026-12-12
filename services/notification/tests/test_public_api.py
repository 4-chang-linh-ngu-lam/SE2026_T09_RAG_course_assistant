from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from notification_service.auth import require_user
from notification_service.db import get_db
from notification_service.main import app
from notification_service.models import EventInbox, Notification


def _insert_notification(factory, recipient_id):
    event_id = uuid4()
    with factory() as session, session.begin():
        session.add(
            EventInbox(
                id=event_id,
                source="core",
                event_type="SOCIAL_POST_CREATED",
                event_version=2,
                occurred_at=datetime.now(UTC),
                request_id=event_id,
                payload={},
                payload_fingerprint="a" * 64,
                status="COMPLETED",
            )
        )
        session.add(
            Notification(
                recipient_id=recipient_id,
                event_id=event_id,
                event_type="SOCIAL_POST_CREATED",
                title="Bài viết mới",
                body="Lớp học có bài viết mới.",
                resource_type="post",
                resource_id=uuid4(),
            )
        )
    with factory() as session:
        return session.query(Notification).filter_by(event_id=event_id).one().id


def test_notification_api_is_user_scoped_and_read_delete_are_idempotent(session_factory):
    user_id, other_user_id = uuid4(), uuid4()
    own_id = _insert_notification(session_factory, user_id)
    other_id = _insert_notification(session_factory, other_user_id)

    def session_dependency():
        with session_factory() as session:
            yield session

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = session_dependency
    app.dependency_overrides[require_user] = lambda: SimpleNamespace(sub=user_id)
    try:
        with TestClient(app) as client:
            page = client.get(f"/api/v1/notifications?user_id={other_user_id}")
            assert page.status_code == 200
            assert page.headers["Cache-Control"] == "no-store"
            assert len(page.json()["items"]) == 1
            assert page.json()["items"][0]["id"] == str(own_id)
            assert page.json()["unread_count"] == 1
            assert client.get("/api/v1/notifications/unread-count").json() == {"unread_count": 1}

            assert client.patch(f"/api/v1/notifications/{own_id}/read").status_code == 200
            assert client.patch(f"/api/v1/notifications/{own_id}/read").json()["read_at"]
            assert client.get("/api/v1/notifications/unread-count").json() == {"unread_count": 0}
            assert client.patch(f"/api/v1/notifications/{other_id}/read").status_code == 404
            assert client.delete(f"/api/v1/notifications/{own_id}").status_code == 204
            assert client.delete(f"/api/v1/notifications/{own_id}").status_code == 204
            assert client.delete(f"/api/v1/notifications/{other_id}").status_code == 404
            assert client.post("/api/v1/notifications/read-all").status_code == 204
        with session_factory() as session:
            other = session.get(Notification, other_id)
            assert other.read_at is None
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_notification_preferences_fail_closed_when_disabling_event_policy_is_unresolved(
    session_factory,
):
    user_id = uuid4()

    def session_dependency():
        with session_factory() as session:
            yield session

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = session_dependency
    app.dependency_overrides[require_user] = lambda: SimpleNamespace(sub=user_id)
    try:
        with TestClient(app) as client:
            defaults = client.get("/api/v1/notification-preferences")
            assert defaults.status_code == 200
            assert defaults.headers["Cache-Control"] == "no-store"
            assert all(item["enabled"] for item in defaults.json()["items"])
            event_type = defaults.json()["items"][0]["event_type"]
            rejected = client.put(
                "/api/v1/notification-preferences",
                json={"event_type": event_type, "enabled": False},
            )
            assert rejected.status_code == 409
            assert (
                client.put(
                    "/api/v1/notification-preferences",
                    json={"event_type": event_type, "enabled": True},
                ).status_code
                == 200
            )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
