import base64
import json
from datetime import datetime
from uuid import UUID


class InvalidDocumentCursor(ValueError):
    pass


def encode_document_cursor(created_at: datetime, item_id: UUID, scope: str) -> str:
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("Cursor timestamp must be timezone-aware")
    if not scope or len(scope) > 256:
        raise ValueError("Cursor scope is invalid")
    payload = json.dumps(
        [scope, created_at.isoformat(), str(item_id)],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def decode_document_cursor(value: str, *, scope: str) -> tuple[datetime, UUID]:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise InvalidDocumentCursor("Cursor is invalid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        encoded_scope, timestamp, item_id = json.loads(raw.decode("ascii"))
        created_at = datetime.fromisoformat(timestamp)
        identifier = UUID(item_id)
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        raise InvalidDocumentCursor("Cursor is invalid") from None
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise InvalidDocumentCursor("Cursor timestamp is invalid")
    if encoded_scope != scope:
        raise InvalidDocumentCursor("Cursor does not match this resource")
    if encode_document_cursor(created_at, identifier, scope) != value:
        raise InvalidDocumentCursor("Cursor is not canonical")
    return created_at, identifier
