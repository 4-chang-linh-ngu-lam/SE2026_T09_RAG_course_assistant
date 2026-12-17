"""Citation location enrichment via Document service with safe fallback handling."""

from __future__ import annotations

import asyncio
import inspect
from uuid import UUID

from rag.generation.tasks.qa.quick import refusal
from rag.generation.tasks.qa.render import render_answer
from starlette.concurrency import run_in_threadpool

from app.common.api import Services
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor.canonical_fallback import resolve_canonical_page
from app.modules.tutor.soft_landing import _SOFT_LANDING_TEXT
from app.runtime.rag_runtime import RagRuntime

_PROJECTION_MISMATCH = object()


def _canonical_records_for(
    runtime: RagRuntime,
    version_id: UUID,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> list[dict]:
    if canonical_records is not None and version_id in canonical_records:
        return list(canonical_records[version_id])
    return runtime.canonical_records(version_id)


def _iter_rendered_citations(rendered: dict):
    for claim in rendered.get("claims") or ():
        for cite in claim.get("citations") or ():
            if isinstance(cite, dict) and not cite.get("masked"):
                yield cite
    for conflict in rendered.get("conflicts") or ():
        if not isinstance(conflict, dict):
            continue
        for side in ("a", "b"):
            cite = conflict.get(side)
            if isinstance(cite, dict) and not cite.get("masked"):
                yield cite


def _locate_figure_cite(services: Services, cite: dict, grant: ActiveGrant) -> None:
    """A machine-read figure citation points at the figure itself (BUSINESS_RULES C7).

    Its spans stand for the figure, not printed text, so Document ``locate`` is never
    asked; the page comes from the figure, and only for a figure of this grant.
    """
    figure = cite.get("figure") if isinstance(cite.get("figure"), dict) else {}
    doc_name = (
        services.document.document_name(grant.document_version_id)
        if hasattr(services.document, "document_name")
        else None
    ) or "Tài liệu lớp học"
    cite["document_id"] = str(grant.document_id)
    location: dict = {"document_name": doc_name}
    if figure.get("document_version_id") != str(grant.document_version_id):
        cite["figure"] = {}
        cite["location"] = location
        return
    page = figure.get("page")
    if type(page) is int and page >= 1:
        location["page"] = page
    if isinstance(figure.get("block_id"), str):
        location["block_id"] = figure["block_id"]
    cite["location"] = location


async def locate_citations(
    services: Services,
    result,
    snapshot: GrantSnapshot,
    *,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> None:
    grants = {grant.source_id: grant for grant in snapshot.grants}
    unique_requests: dict[tuple, tuple[ActiveGrant, tuple]] = {}
    cite_keys: list[tuple[dict, tuple]] = []
    for cite in _iter_rendered_citations(result.rendered):
        source_id = cite["source_id"]
        grant = grants.get(source_id)
        if grant is None:
            raise AppError(403)
        if cite.get("kind") == "figure_reading":
            _locate_figure_cite(services, cite, grant)
            continue
        spans = tuple((span["start"], span["end"]) for span in cite["source_spans"])
        pages = tuple(span.get("page") for span in cite["source_spans"])
        key = (source_id, spans, pages)
        cite_keys.append((cite, key))
        if key not in unique_requests:
            unique_requests[key] = (grant, spans)

    locate_fn = services.document.locate
    accepts_snapshot = "verified_snapshot" in inspect.signature(locate_fn).parameters

    async def _fetch(key: tuple, grant: ActiveGrant, spans: tuple):
        try:
            if accepts_snapshot:
                location = await locate_fn(
                    snapshot.class_id,
                    snapshot.school_id,
                    grant,
                    spans,
                    services.correlation_id,
                    verified_snapshot=snapshot,
                )
            else:
                location = await locate_fn(
                    snapshot.class_id,
                    snapshot.school_id,
                    grant,
                    spans,
                    services.correlation_id,
                )
            return key, location
        except AppError as exc:
            if exc.status_code == 409:
                logger.warning("locate_projection_version_mismatch")
                return key, _PROJECTION_MISMATCH
            if exc.status_code != 503:
                raise
            return key, None

    locations = dict(
        await asyncio.gather(
            *(_fetch(key, grant, spans) for key, (grant, spans) in unique_requests.items())
        )
    )
    locate_verified_cites: set[tuple] = set()
    pending_page_lookup: list[tuple[int, UUID, str | None, list | tuple]] = []
    cite_metadata: list[tuple[dict, tuple, ActiveGrant, object, int | None]] = []
    for idx, (cite, key) in enumerate(cite_keys):
        grant, _ = unique_requests[key]
        location = locations[key]
        cite["document_id"] = str(grant.document_id)
        explicit_page = next(
            (
                span["page"]
                for span in cite.get("source_spans", ())
                if isinstance(span, dict) and type(span.get("page")) is int and span["page"] >= 1
            ),
            None,
        )
        cite_metadata.append((cite, key, grant, location, explicit_page))
        if location is _PROJECTION_MISMATCH:
            continue
        if location is not None:
            locate_verified_cites.add((id(cite), key))
            if explicit_page is None:
                loc_probe = location.model_dump(exclude_none=True)
                if "page" not in loc_probe and "slide" not in loc_probe:
                    pending_page_lookup.append(
                        (
                            idx,
                            grant.document_version_id,
                            cite.get("quote"),
                            cite.get("source_spans", ()),
                        )
                    )
        elif explicit_page is None:
            pending_page_lookup.append(
                (
                    idx,
                    grant.document_version_id,
                    cite.get("quote"),
                    cite.get("source_spans", ()),
                )
            )

    resolved_pages: dict[int, int | None] = {}
    if pending_page_lookup:
        def _lookup_pages() -> dict[int, int | None]:
            return {
                idx: resolve_canonical_page(
                    _canonical_records_for(services.runtime, version_id, canonical_records),
                    quote,
                    spans,
                )
                for idx, version_id, quote, spans in pending_page_lookup
            }

        resolved_pages = await run_in_threadpool(_lookup_pages)

    for idx, (cite, _key, grant, location, explicit_page) in enumerate(cite_metadata):
        if location is _PROJECTION_MISMATCH:
            doc_name = (
                services.document.document_name(grant.document_version_id)
                if hasattr(services.document, "document_name")
                else None
            ) or "Tài liệu lớp học"
            # Architecture contract: on projection_version mismatch, omit page/slide numbers.
            cite["location"] = {"document_name": doc_name}
        elif location is not None:
            loc_dict = location.model_dump(exclude_none=True)
            if explicit_page is not None:
                loc_page = loc_dict.get("slide") if "slide" in loc_dict else loc_dict.get("page")
                if loc_page is not None and loc_page != explicit_page:
                    for stale_key in ("section", "block_id", "bbox"):
                        loc_dict.pop(stale_key, None)
                if "slide" in loc_dict:
                    loc_dict["slide"] = explicit_page
                else:
                    loc_dict["page"] = explicit_page
            elif "page" not in loc_dict and "slide" not in loc_dict:
                resolved_page = resolved_pages.get(idx)
                if resolved_page is not None:
                    loc_dict["page"] = resolved_page
            cite["location"] = loc_dict
        else:
            page = explicit_page if explicit_page is not None else resolved_pages.get(idx)
            doc_name = (
                services.document.document_name(grant.document_version_id)
                if hasattr(services.document, "document_name")
                else None
            ) or "Tài liệu lớp học"
            if page is not None:
                cite["location"] = {"document_name": doc_name, "page": page}
            else:
                cite["location"] = {"document_name": doc_name}

    is_soft_landing = bool(result.rendered.pop("_soft_landing", False))
    if is_soft_landing:
        verified_cites: list[dict] = []
        seen_pages: set[tuple[str, int]] = set()
        cite_key_map = {id(c): k for c, k in cite_keys}
        for claim in result.rendered.get("claims") or ():
            for cite in claim.get("citations") or ():
                k = cite_key_map.get(id(cite))
                if k is None or (id(cite), k) not in locate_verified_cites:
                    continue
                doc_id = cite.get("document_id")
                loc = cite.get("location") or {}
                page_num = loc.get("slide") if "slide" in loc else loc.get("page")
                if (
                    not isinstance(doc_id, str)
                    or not doc_id
                    or type(page_num) is not int
                    or page_num < 1
                ):
                    continue
                if (doc_id, page_num) in seen_pages:
                    continue
                seen_pages.add((doc_id, page_num))
                verified_cites.append(cite)
                if len(verified_cites) >= 2:
                    break
            if len(verified_cites) >= 2:
                break
        if verified_cites:
            result.rendered["claims"] = [
                {
                    "text": _SOFT_LANDING_TEXT,
                    "basis": "source",
                    "citations": verified_cites,
                }
            ]
        else:
            preserved_step = result.rendered.get("step")
            req_sources = result.rendered.get("_required_sources")
            fallback = render_answer(refusal("no_evidence"), lambda _s, _sp: None)
            if preserved_step is not None:
                fallback["step"] = preserved_step
            if req_sources is not None:
                fallback["_required_sources"] = req_sources
            result.rendered = fallback
