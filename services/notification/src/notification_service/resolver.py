from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError

from notification_service.config import Settings, settings
from notification_service.contracts import (
    CoreEventResolutionRequest,
    CoreEventResolutionResponse,
    CoreRecipientResolutionRequest,
    CoreRecipientResolutionResponse,
    EventEnvelope,
    LearningResolutionRequest,
    LearningResolutionResponse,
)
from notification_service.core_clients import (
    CoreIdentityUnavailable,
    InternalServiceClient,
    InternalServiceRejected,
)


@dataclass(frozen=True)
class ResolvedNotification:
    recipients: tuple[UUID, ...]
    resource_type: str | None
    resource_id: UUID | None


class RecipientResolutionUnavailable(Exception):
    pass


class RecipientResolutionRejected(Exception):
    pass


class RecipientResolver:
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        core_client: InternalServiceClient | None = None,
        learning_client: InternalServiceClient | None = None,
    ):
        self.configuration = configuration
        self.core_client = core_client or InternalServiceClient(
            configuration,
            audience="core",
            scope="core:notifications:resolve",
            base_url=configuration.core_api_url,
        )
        self.learning_client = learning_client or InternalServiceClient(
            configuration,
            audience="learning",
            scope="learning:notifications:resolve",
            base_url=configuration.learning_api_url,
        )

    def resolve(self, event: EventEnvelope) -> ResolvedNotification:
        try:
            if event.source == "core":
                return self._resolve_core_event(event)
            return self._resolve_learning_event(event)
        except CoreIdentityUnavailable:
            raise RecipientResolutionUnavailable("Recipient dependency is unavailable") from None
        except InternalServiceRejected:
            raise RecipientResolutionRejected("Recipient resolver rejected the event") from None

    def _resolve_core_event(self, event: EventEnvelope) -> ResolvedNotification:
        response = self.core_client.post(
            "/internal/v1/notifications/resolve-core-event",
            CoreEventResolutionRequest(
                event_id=event.event_id,
                event_type=event.event_type,
                event_version=event.event_version,
                occurred_at=event.occurred_at,
                payload=event.payload,
            ).model_dump(mode="json"),
            event.request_id,
        )
        try:
            resolved = CoreEventResolutionResponse.model_validate(response)
        except ValidationError:
            raise RecipientResolutionUnavailable("Core recipient response is invalid") from None
        resource_type, resource_id = _core_resource(event.event_type, resolved.safe_payload)
        return ResolvedNotification(
            tuple(sorted(set(resolved.recipient_ids))), resource_type, resource_id
        )

    def _resolve_learning_event(self, event: EventEnvelope) -> ResolvedNotification:
        response = self.learning_client.post(
            "/internal/v1/notifications/resolve-event",
            LearningResolutionRequest(
                event_id=event.event_id,
                event_type=event.event_type,
                event_version=event.event_version,
                payload=event.payload,
            ).model_dump(mode="json"),
            event.request_id,
        )
        try:
            target = LearningResolutionResponse.model_validate(response)
        except ValidationError:
            raise RecipientResolutionUnavailable("Learning recipient context is invalid") from None
        resolved_response = self.core_client.post(
            "/internal/v1/notifications/resolve-recipients",
            CoreRecipientResolutionRequest(
                classroom_id=target.classroom_id,
                recipient_kind=target.recipient_kind,
                user_ids=target.user_ids,
                exclude_user_ids=target.exclude_user_ids,
            ).model_dump(mode="json"),
            event.request_id,
        )
        try:
            resolved = CoreRecipientResolutionResponse.model_validate(resolved_response)
        except ValidationError:
            raise RecipientResolutionUnavailable("Core recipient response is invalid") from None
        return ResolvedNotification(
            tuple(sorted(set(resolved.recipient_ids))), target.resource_type, target.resource_id
        )

    def close(self) -> None:
        self.core_client.close()
        self.learning_client.close()


def _core_resource(event_type: str, payload: dict) -> tuple[str | None, UUID | None]:
    if event_type == "SOCIAL_POST_CREATED":
        return "post", _uuid(payload.get("post_id"))
    if event_type == "SOCIAL_COMMENT_CREATED":
        return "post", _uuid(payload.get("post_id"))
    if event_type == "CALENDAR_DEADLINE_CHANGED":
        return "calendar", _uuid(payload.get("event_id"))
    if event_type.startswith("HOMEROOM_"):
        return "classroom", _uuid(payload.get("homeroom_id") or payload.get("class_id"))
    return "classroom", _uuid(payload.get("class_id"))


def _uuid(value) -> UUID | None:
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, TypeError):
        return None
