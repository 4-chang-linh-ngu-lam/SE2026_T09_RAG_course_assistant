from app.modules.classroom.schemas import AuthorizationAction

DOCUMENT_AUTHORIZATION_ACTIONS = frozenset(
    {
        AuthorizationAction.DOCUMENT_READ,
        AuthorizationAction.DOCUMENT_SHARE,
        AuthorizationAction.DOCUMENT_MANAGE,
    }
)
AI_AUTHORIZATION_ACTIONS = frozenset({AuthorizationAction.AI_QUERY})


def service_may_authorize(service_id: str, action: AuthorizationAction) -> bool:
    return action in {
        "document": DOCUMENT_AUTHORIZATION_ACTIONS,
        "ai": AI_AUTHORIZATION_ACTIONS,
    }.get(service_id, frozenset())
