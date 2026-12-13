"""Figures of the evidence pages that an item may print with its question (§9.5.5).

The AI service attaches to each canonical record the figure blocks of its page
(``record["figures"]``: document/version/block ids, page, caption, description).
The model never sees the image: it may only name one enumerated figure (``F1``…)
when the evidence text explains what that figure shows, and the question must
stay answerable from the cited text. The validator then copies a *reference*
into ``item["blocks"]``; the image itself is served by the Document service
with the document's live access rules (revoked → hidden, teacher library →
never shown to students).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

MAX_FIGURES = 4
CAPTION_CHARS = 300
DESCRIPTION_CHARS = 400
_REF_KEYS = ("document_id", "document_version_id", "block_id")


def _is_figure(fig: object) -> bool:
    return isinstance(fig, Mapping) and all(isinstance(fig.get(k), str) and fig.get(k) for k in _REF_KEYS)


def evidence_figures(evidence: Sequence[Mapping]) -> list[dict]:
    """Figures on the evidence pages, numbered ``F1``… in evidence order (each once)."""
    out: list[dict] = []
    seen: set[tuple] = set()
    for item in evidence:
        record = item["record"] if isinstance(item.get("record"), Mapping) else item
        for fig in record.get("figures") or []:
            if not _is_figure(fig):
                continue
            key = (fig["document_version_id"], fig["block_id"])
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": f"F{len(out) + 1}", **{k: fig[k] for k in _REF_KEYS},
                        "page": fig.get("page") if isinstance(fig.get("page"), int) else None,
                        "caption": str(fig.get("caption") or "")[:CAPTION_CHARS],
                        "description": str(fig.get("description") or "")[:DESCRIPTION_CHARS]})
            if len(out) >= MAX_FIGURES:
                return out
    return out


def prompt_figures(figures: Sequence[Mapping]) -> list[dict]:
    return [{"id": f["id"], "page": f["page"], "caption": f["caption"],
             **({"description": f["description"]} if f["description"] else {})} for f in figures]


def figure_block(fig: Mapping) -> dict:
    """Learning ``ContentBlock`` of kind ``image``: a reference, never image bytes."""
    block = {"kind": "image", "caption": fig["caption"], **{k: fig[k] for k in _REF_KEYS}}
    if fig.get("page"):
        block["page"] = fig["page"]
    return block


def is_image_block(block: object) -> bool:
    return isinstance(block, Mapping) and block.get("kind") == "image" and _is_figure(block)


def same_image(a: Mapping, b: Mapping) -> bool:
    return all(a.get(k) == b.get(k) for k in _REF_KEYS)
