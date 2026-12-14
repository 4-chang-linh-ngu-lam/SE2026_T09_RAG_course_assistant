from app.modules.classroom.schemas import AuthorizationAction

DOCUMENT_AUTHORIZATION_ACTIONS = frozenset(
    {
        AuthorizationAction.DOCUMENT_READ,
        AuthorizationAction.DOCUMENT_SHARE,
        AuthorizationAction.DOCUMENT_MANAGE,
    }
)


def service_may_authorize(service_id: str, action: AuthorizationAction) -> bool:
    return service_id == "document" and action in DOCUMENT_AUTHORIZATION_ACTIONS
