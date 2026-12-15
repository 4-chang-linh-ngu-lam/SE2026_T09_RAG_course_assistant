"""Figure references attached to a tutor answer (reference only, never image bytes).

A figure is attached only for a claim that survived verification, and only when one of
that claim's citations is tied to the figure:

1. ``reading``: the citation is the machine reading of that figure (BUSINESS_RULES C7);
2. ``anchor``: the cited text refers to the figure ("như hình vẽ", "xem Hình 2") or is
   its printed caption, as the canonical projection records with ``figure_refs``;
3. ``caption``: the figure's caption is part of the cited quote (older indexes);
4. ``page``: last resort, only when nothing above matched, the question is about a
   figure and the cited page holds at most two figures.

A claim the verifier removed has no citations here, so its figures go with it. Document
serves the image under the viewer's current grant (B7); the answer stores references.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.integrations.document_client import GrantSnapshot

DEFAULT_MAX_MEDIA = 4
_CAPTION_PROBE = 40
_MAX_PAGE_FIGURES = 2
_TIERS = ("reading", "anchor", "caption", "page")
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
    for span in cite.get("source_spans") or ():
        if isinstance(span, dict) and type(span.get("page")) is int and span["page"] >= 1:
            return span["page"]
    return None


def _text_spans(cite: dict) -> list[tuple[int, int]]:
    spans = []
    for span in cite.get("source_spans") or ():
        if not isinstance(span, dict) or isinstance(span.get("figure"), dict):
            continue
        start, end = span.get("start"), span.get("end")
        if type(start) is int and type(end) is int and end > start:
            spans.append((start, end))
    return spans


def _find_figure(by_page: dict, block_id: str, page: int | None) -> tuple[int | None, dict | None]:
    pages = [page] if page in by_page else []
    pages += [p for p in by_page if p != page]
    for number in pages:
        for figure in by_page.get(number) or ():
            if figure.get("block_id") == block_id:
                return number, figure
    return None, None


def select_media(
    rendered: dict,
    snapshot: GrantSnapshot,
    figure_indexes: dict[UUID, dict[str, Any]],
    question: str,
    *,
    limit: int = DEFAULT_MAX_MEDIA,
) -> list[dict]:
    """Figures tied to the surviving claims' citations, strongest tie first."""
    if limit <= 0 or rendered.get("status") in {"refused", "source_access_revoked"}:
        return []
    versions = {grant.source_id: grant.document_version_id for grant in snapshot.grants}
    wants_figure = asks_about_figure(question)
    picked: dict[tuple[UUID, str], dict] = {}
    page_only: dict[tuple[UUID, str], dict] = {}

    def add(bucket: dict, version_id: UUID, source_id: str, page: int | None, figure: dict,
            via: str, claim_index: int) -> None:
        block_id = figure.get("block_id")
        if not isinstance(block_id, str) or not block_id:
            return
        key = (version_id, block_id)
        item = bucket.get(key)
        if item is None:
            item = {
                "kind": "image",
                "caption": figure.get("caption") or figure.get("description") or "",
                "document_id": figure.get("document_id"),
                "document_version_id": str(version_id),
                "block_id": block_id,
                "page": page,
                "source_id": source_id,
                "via": via,
                "claim_indexes": [],
            }
            bucket[key] = item
        elif _TIERS.index(via) < _TIERS.index(item["via"]):
            item["via"] = via
        if claim_index not in item["claim_indexes"]:
            item["claim_indexes"].append(claim_index)

    for claim_index, claim in enumerate(rendered.get("claims") or ()):
        for cite in claim.get("citations") or ():
            if not isinstance(cite, dict) or cite.get("masked"):
                continue
            source_id = cite.get("source_id")
            version_id = versions.get(source_id) if isinstance(source_id, str) else None
            if version_id is None:
                continue
            by_page = (figure_indexes.get(version_id) or {}).get("by_page") or {}
            page = _page_of(cite)
            if cite.get("kind") == "figure_reading":
                meta = cite.get("figure") if isinstance(cite.get("figure"), dict) else {}
                block_id = meta.get("block_id")
                if meta.get("document_version_id") != str(version_id) or not isinstance(block_id, str):
                    continue
                found_page, figure = _find_figure(by_page, block_id, page)
                figure = figure or {"block_id": block_id, "document_id": cite.get("document_id")}
                add(picked, version_id, source_id, found_page or page, figure, "reading", claim_index)
                continue
            spans = _text_spans(cite)
            quote = _fold(cite.get("quote"))
            pages = [page] if page is not None else list(by_page)
            for number in pages:
                on_page = [f for f in by_page.get(number) or () if isinstance(f, dict)]
                for figure in on_page:
                    if any(
                        max(a_start, s_start) < min(a_end, s_end)
                        for a_start, a_end in figure.get("anchors") or ()
                        for s_start, s_end in spans
                    ):
                        add(picked, version_id, source_id, number, figure, "anchor", claim_index)
                        continue
                    caption = _fold(figure.get("caption"))
                    if len(caption) >= 8 and caption[:_CAPTION_PROBE] in quote:
                        add(picked, version_id, source_id, number, figure, "caption", claim_index)
                if (
                    page is not None
                    and wants_figure
                    and 0 < len(on_page) <= _MAX_PAGE_FIGURES
                    and all(f.get("paged", True) for f in on_page)
                ):
                    for figure in on_page:
                        add(page_only, version_id, source_id, number, figure, "page", claim_index)

    chosen = sorted(picked.values(), key=lambda item: _TIERS.index(item["via"]))
    if not chosen:
        chosen = list(page_only.values())
    return chosen[:limit]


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
