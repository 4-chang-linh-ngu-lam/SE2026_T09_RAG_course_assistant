import base64
from datetime import UTC, datetime
from uuid import UUID


def encode_cursor(user_id: UUID, created_at: datetime, item_id: UUID) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    else:
        created_at = created_at.astimezone(UTC)
    raw = f"{user_id}|{created_at.isoformat()}|{item_id}".encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(value: str, user_id: UUID) -> tuple[datetime, UUID]:
    try:
        if not value or len(value) > 512:
            raise ValueError
        padded = value + "=" * (-len(value) % 4)
        raw_user, raw_time, raw_id = base64.urlsafe_b64decode(padded).decode("utf-8").split("|", 2)
        if UUID(raw_user) != user_id:
            raise ValueError
        created_at = datetime.fromisoformat(raw_time)
        if created_at.utcoffset() is None:
            raise ValueError
        return created_at, UUID(raw_id)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("Invalid notification cursor") from None
