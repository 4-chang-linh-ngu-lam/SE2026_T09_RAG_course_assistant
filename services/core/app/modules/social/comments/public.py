from uuid import UUID

from sqlalchemy.orm import Session

from app.modules.social.comments.repository import CommentsRepository

__all__ = ["count_comments_by_posts"]


def count_comments_by_posts(post_ids: list[UUID], *, session: Session) -> dict[UUID, int]:
    return CommentsRepository(session).count_by_posts(post_ids)
