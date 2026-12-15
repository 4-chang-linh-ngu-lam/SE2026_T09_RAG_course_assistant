"""Figure references attached to a tutor answer (reference only, never image bytes).

A figure is attached only when the answer already cites the page that holds it, so the
student sees nothing the citations do not already vouch for. Document serves the image
under the viewer's current grant (BUSINESS_RULES B7); the answer stores references only.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.integrations.document_client import GrantSnapshot

DEFAULT_MAX_MEDIA = 4
_CAPTION_PROBE = 40
_FIGURE_QUESTION = re.compile(
    r"\b(hình(\s+vẽ)?|đồ\s*thị|sơ\s*đồ|biểu\s*đồ|bảng\s*biến\s*thiên|"
    r"figure|fig\.|chart|diagram|graph|plot)\b",
    re.IGNORECASE,
)


def asks_about_figure(question: str) -> bool:
    return bool(question) and _FIGURE_QUESTION.search(question) is not None


def _fold(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


def _page_of(cite: dict) -> int | None:
    location = cite.get("location") or {}
    for key in ("slide", "page"):
        value = location.get(key)
        if type(value) is int and value >= 1:
            return value
    return None


def _cited_pages(rendered: dict, snapshot: GrantSnapshot) -> list[tuple[UUID, str, int, str]]:
    """Distinct ``(version_id, source_id, page, quote)`` for unmasked, located citations."""
    versions = {grant.source_id: grant.document_version_id for grant in snapshot.grants}
    seen: set[tuple[str, int]] = set()
    pages: list[tuple[UUID, str, int, str]] = []
    for claim in rendered.get("claims") or ():
        for cite in claim.get("citations") or ():
            if not isinstance(cite, dict) or cite.get("masked"):
                continue
            source_id = cite.get("source_id")
            page = _page_of(cite)
            if not isinstance(source_id, str) or page is None:
                continue
            version_id = versions.get(source_id)
            if version_id is None:
                continue
            key = (source_id, page)
            if key in seen:
                continue
            seen.add(key)
            pages.append((version_id, source_id, page, _fold(cite.get("quote"))))
    return pages


def select_media(
    rendered: dict,
    snapshot: GrantSnapshot,
    figure_indexes: dict[UUID, dict[str, Any]],
    question: str,
    *,
    limit: int = DEFAULT_MAX_MEDIA,
) -> list[dict]:
    """Figures on cited pages, strongest evidence first.

    Strong: the figure's caption is part of the cited quote (the projection folds the
    caption into the text under the figure's block). Weak: the question is about a
    figure and the figure sits on a cited page (paged formats only). Anything else is
    left out.
    """
    if limit <= 0 or rendered.get("status") in {"refused", "source_access_revoked"}:
        return []
    wants_figure = asks_about_figure(question)
    strong: list[dict] = []
    weak: list[dict] = []
    emitted: set[tuple[UUID, str]] = set()
    for version_id, source_id, page, quote in _cited_pages(rendered, snapshot):
        index = figure_indexes.get(version_id) or {}
        for figure in (index.get("by_page") or {}).get(page, ()):
            block_id = figure.get("block_id")
            if not isinstance(block_id, str) or (version_id, block_id) in emitted:
                continue
            caption = _fold(figure.get("caption"))
            is_strong = len(caption) >= 8 and caption[:_CAPTION_PROBE] in quote
            # A figure without a page position (DOCX/HTML: the whole file is one "page")
            # is not "on the cited page" in any useful sense; only its caption can tie it.
            if not is_strong and (not wants_figure or figure.get("paged") is False):
                continue
            emitted.add((version_id, block_id))
            item = {
                "kind": "image",
                "caption": figure.get("caption") or figure.get("description") or "",
                "document_id": figure.get("document_id"),
                "document_version_id": str(version_id),
                "block_id": block_id,
                "page": page,
                "source_id": source_id,
            }
            (strong if is_strong else weak).append(item)
    return (strong + weak)[:limit]


def drop_unreadable_media(rendered: dict, source_ids: frozenset[str]) -> None:
    """Remove figures whose source is no longer readable; remove all when any claim is masked."""
    media = rendered.get("media")
    if not media:
        return
    kept = [m for m in media if isinstance(m, dict) and m.get("source_id") in source_ids]
    if kept:
        rendered["media"] = kept
    else:
        rendered.pop("media", None)
