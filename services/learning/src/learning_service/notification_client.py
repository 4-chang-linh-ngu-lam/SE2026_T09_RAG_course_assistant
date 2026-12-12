from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from lumi_service_auth import ServiceJwtConfigurationError, cloud_run_iam_auth, issue_service_jwt
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from learning_service.config import Settings, settings
from learning_service.service_auth import service_auth_config


class NotificationDeliveryError(Exception):
    """A retryable Notification HTTP outcome."""

    def __init__(self, message: str, *, retry_after_seconds: int | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class NotificationEventRejected(Exception):
    """Notification confirmed that this event envelope is invalid or conflicts."""


class _Accepted(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    accepted: StrictBool


class NotificationEventClient:
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.Client | None = None,
        token_issuer: Callable[..., str] = issue_service_jwt,
    ):
        self.configuration = configuration
        self.token_issuer = token_issuer
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(configuration.notification_timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            auth=cloud_run_iam_auth(
                configuration.cloud_run_iam_auth_enabled,
                [configuration.notification_api_url],
            ),
        )
        self.owns_client = client is None
        parsed = urlsplit(configuration.notification_api_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise NotificationDeliveryError("Notification API URL is invalid")
        self.origin = f"{parsed.scheme}://{parsed.netloc}"

    def dispatch(
        self, event_type: str, event_id: str, payload: dict, occurred_at: datetime
    ) -> None:
        if self.configuration.service_jwt_identity != "learning":
            raise NotificationDeliveryError("Learning Service JWT identity is not configured")
        try:
            service_token = self.token_issuer(
                service_auth_config(self.configuration),
                audience="notification",
                scopes={"notification:events:write"},
            )
        except ServiceJwtConfigurationError:
            raise NotificationDeliveryError("Learning Service JWT is not configured") from None
        event_uuid = UUID(event_id)
        headers = {
            "Authorization": f"Bearer {service_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Correlation-ID": str(event_uuid),
            "X-Request-ID": str(event_uuid),
        }
        envelope = {
            "event_id": str(event_uuid),
            "event_type": event_type,
            "event_version": 1,
            "source": "learning",
            "occurred_at": occurred_at.isoformat(),
            "request_id": str(payload.get("request_id") or event_uuid),
            "payload": payload,
        }
        try:
            response = self.client.post(
                f"{self.origin}/internal/v1/events",
                json=envelope,
                headers=headers,
            )
        except httpx.RequestError:
            raise NotificationDeliveryError("Notification service is unavailable") from None
        if response.status_code in {408, 425, 429}:
            retry_after = response.headers.get("Retry-After")
            try:
                retry_after_seconds = int(retry_after) if retry_after else None
            except ValueError:
                retry_after_seconds = None
            raise NotificationDeliveryError(
                "Notification service is throttling delivery",
                retry_after_seconds=retry_after_seconds
                if retry_after_seconds and retry_after_seconds > 0
                else None,
            )
        if response.status_code == 409 or 400 <= response.status_code < 500:
            raise NotificationEventRejected(f"HTTP_{response.status_code}")
        if response.status_code != 202 or response.headers.get("X-Correlation-ID") != str(
            event_uuid
        ):
            raise NotificationDeliveryError("Notification acceptance could not be verified")
        try:
            accepted = _Accepted.model_validate_json(response.content)
        except (ValidationError, ValueError, TypeError):
            raise NotificationDeliveryError("Notification acknowledgement is invalid") from None
        if accepted.event_id != event_uuid or not accepted.accepted:
            raise NotificationDeliveryError("Notification acknowledgement identity mismatched")

    def close(self) -> None:
        if self.owns_client:
            self.client.close()
