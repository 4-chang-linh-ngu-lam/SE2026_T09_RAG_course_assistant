"""Evidence-bound prompts and strict structural citation checks, not an NLI judge."""
from __future__ import annotations

import copy
import hashlib
import json
import re

from ..citations.evidence_sanitizer import sanitize_evidence_items
from ..citations.source_quotes import source_bound_schema, source_quote_enums
from ..citations.span_mapping import quote_spans
from .prompts import (  # noqa: F401 - re-exported for backward compatibility
    ADAPTIVE_ANSWER_SYSTEM,
    ADAPTIVE_ANSWER_VERSION,
    ANSWER_POLICIES,
    ANSWER_VERSION,
    DIRECT_ANSWER_SYSTEM,
    DIRECT_ANSWER_VERSION,
    EDU_TUTOR_ANSWER_VERSION,
    EDU_TUTOR_SYSTEM,
    FOCUSED_ANSWER_VERSION,
    FOCUSED_SYSTEM,
    QUESTION_FOCUSED_ANSWER_VERSION,
    QUESTION_FOCUSED_SYSTEM,
    REASONED_SYNTHESIS_ANSWER_VERSION,
    REASONED_SYNTHESIS_SYSTEM,
    SOURCE_QUOTES_ANSWER_VERSION,
    SOURCE_SYSTEM,
    STEP_BY_STEP_ANSWER_VERSION,
    STEP_BY_STEP_SYSTEM,
    SYSTEM,
    _format_conversation_history,
    _policy,
    answer_version,
)
from .reasoned_synthesis import (  # noqa: F401 - re-exported for backward compatibility
    _answer_matches_fact_object,
    _reasoned_quote_spans,
    is_boolean_query,
    reasoned_synthesis_messages_for,
    reasoned_synthesis_schema,
    validate_reasoned_synthesis,
)

_INLINE_LATEX_RE = re.compile(r"\\\((.+?)\\\)", re.DOTALL)
_DISPLAY_LATEX_RE = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)


def normalize_latex_delimiters(text: str) -> str:
    """Normalize \\(...\\) and \\[...\\] into KaTeX-standard $...$ and $$...$$."""
    if not isinstance(text, str) or ("\\(" not in text and "\\[" not in text):
        return text
    out = _DISPLAY_LATEX_RE.sub(lambda m: f"$${m.group(1).strip()}$$", text)
    out = _INLINE_LATEX_RE.sub(lambda m: f"${m.group(1).strip()}$", out)
    return out


def has_balanced_latex(text: str) -> bool:
    """Check that unescaped $ and $$ delimiters are balanced for KaTeX rendering."""
    if not isinstance(text, str) or "$" not in text:
        return True
    i, n = 0, len(text)
    in_display = False
    in_inline = False
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "$":
            if i + 1 < n and text[i + 1] == "$" and not in_inline:
                in_display = not in_display
                i += 2
                continue
            if not in_display:
                in_inline = not in_inline
            i += 1
            continue
        i += 1
    return not in_display and not in_inline



_VISUAL_ASSET_PUBLIC_KEYS = ("asset_id", "kind", "label", "page", "caption")
_VISUAL_QUERY_CUE = re.compile(
    r"\b(?:hình vẽ|hình|ảnh|biểu đồ|đồ thị|sơ đồ|bảng|mũi tên|trục|"
    r"figure|fig\.?|image|chart|graph|diagram|table|plot)\b",
    re.IGNORECASE,
)


def _public_assets(assets):
    if not isinstance(assets, list):
        return []
    out = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        aid = asset.get("asset_id")
        if not isinstance(aid, str) or not aid.strip():
            continue
        out.append({k: asset[k] for k in _VISUAL_ASSET_PUBLIC_KEYS if k in asset and asset[k] is not None})
    return out


def _evidence_asset_map(evidence):
    allowed = {}
    for item in evidence:
        if not isinstance(item, dict):
            continue
        record = item.get("record", {})
        source_id = record.get("source_id", "") if isinstance(record, dict) else ""
        for asset in item.get("assets") or ():
            if not isinstance(asset, dict):
                continue
            aid = asset.get("asset_id")
            if not isinstance(aid, str) or not aid.strip() or aid in allowed:
                continue
            public = {k: asset[k] for k in _VISUAL_ASSET_PUBLIC_KEYS if k in asset and asset[k] is not None}
            allowed[aid] = {
                **public,
                "source_id": source_id,
                "evidence_id": item.get("id", ""),
            }
    return allowed


def attach_visual_evidence(messages, evidence, *, query="", max_images=2):
    """Attach up to ``max_images`` authorized visual assets as OpenAI/NIM multimodal blocks.

    Only assets with an explicit ``data:image/...`` or ``https://`` ``image_url``
    already present on the authorized evidence items are attached. Text-only
    evidence passes through untouched.
    """
    if type(max_images) is not int or not 1 <= max_images <= 4:
        raise ValueError("max_images must be an integer in 1..4")
    if not messages or not isinstance(messages[-1], dict) or not isinstance(messages[-1].get("content"), str):
        return messages, []
    candidates = []
    seen = set()
    query_cf = query.casefold() if isinstance(query, str) else ""
    wants_visual = bool(_VISUAL_QUERY_CUE.search(query_cf))
    for item in evidence:
        if not isinstance(item, dict):
            continue
        for asset in item.get("assets") or ():
            if not isinstance(asset, dict):
                continue
            aid = asset.get("asset_id")
            url = asset.get("image_url")
            if (not isinstance(aid, str) or not aid.strip() or aid in seen
                    or not isinstance(url, str)
                    or not (url.startswith("data:image/") or url.startswith("https://"))):
                continue
            label = str(asset.get("label") or aid)
            priority = 0 if (label.casefold() in query_cf and label) else (1 if wants_visual else 2)
            seen.add(aid)
            candidates.append((priority, len(candidates), aid, label, url))
    if not candidates:
        return messages, []
    candidates.sort(key=lambda row: (row[0], row[1]))
    chosen = candidates[:max_images]
    updated = copy.deepcopy(messages)
    blocks = [{"type": "text", "text": updated[-1]["content"]}]
    attached_ids = []
    for _prio, _idx, aid, label, url in chosen:
        blocks.append({"type": "text", "text": f"[Hình ảnh đính kèm: {label} | asset_id={aid}]"})
        blocks.append({"type": "image_url", "image_url": {"url": url}})
        attached_ids.append(aid)
    updated[-1]["content"] = blocks
    return updated, attached_ids


def evidence_items(context):
    return [{"id": f"S{i}", "text": item["text"],
             **({"source_warnings": list(item["source_quality_warnings"])} if item.get("source_quality_warnings") else {}),
             **({"assets": copy.deepcopy(item["assets"])} if isinstance(item.get("assets"), list) and item["assets"] else {}),
             "title": " > ".join(item["section_path"]), "record": copy.deepcopy(item)}
            for i, item in enumerate(context["items"], 1)]




def messages_for(query, evidence, context_hint="", *, policy="baseline", recent_turns=()):
    policy = _policy(policy)
    safe_evidence = sanitize_evidence_items(evidence)
    payload_evidence = []
    for e in safe_evidence:
        entry = {k: e[k] for k in ("id", "title", "text", "source_warnings") if k in e}
        pub_assets = _public_assets(e.get("assets"))
        if pub_assets:
            entry["assets"] = pub_assets
        payload_evidence.append(entry)
    payload = {"question": query, "context_hint": context_hint}
    history = _format_conversation_history(recent_turns)
    if history:
        payload["conversation_history"] = history
    payload["evidence"] = payload_evidence
    system = {"baseline": SYSTEM, "question_focused": QUESTION_FOCUSED_SYSTEM,
              "direct_answer": DIRECT_ANSWER_SYSTEM,
              "adaptive_answer": ADAPTIVE_ANSWER_SYSTEM,
              "step_by_step": STEP_BY_STEP_SYSTEM,
              "edu_tutor": EDU_TUTOR_SYSTEM,
              "focused_quotes": FOCUSED_SYSTEM,
              "source_quotes": SOURCE_SYSTEM}[policy]
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]



def answer_schema(evidence, *, policy="baseline"):
    policy = _policy(policy)
    if policy == "source_quotes":
        schema = source_bound_schema(evidence)
        # The prototype's default remains equivalent to its original contract;
        # this declared profile expands only the requested claim count.
        schema["properties"]["claims"]["maxItems"] = 6
        return schema
    citation = {"type": "object", "additionalProperties": False,
        "required": ["id", "quote"] if policy == "focused_quotes" else ["id"],
        "properties": {"id": {"type": "string", "enum": [e["id"] for e in evidence]}}}
    if policy == "focused_quotes":
        citation["properties"]["quote"] = {"type": "string", "minLength": 3, "maxLength": 160}
    claim = {"type": "object", "additionalProperties": False,
        "required": ["text", "evidence"], "properties": {
            "text": {"type": "string", "minLength": 1, "maxLength": 1600},
            "evidence": {"type": "array", "minItems": 1, "maxItems": 2,
                         "items": citation}}}
    if policy == "edu_tutor":
        asset_ids = list(_evidence_asset_map(evidence).keys())
        media_refs_schema = (
            {"type": "array", "maxItems": 4, "items": {"type": "string", "enum": asset_ids}}
            if asset_ids else
            {"type": "array", "maxItems": 0, "items": {"type": "string"}}
        )
        return {
            "type": "object", "additionalProperties": False,
            "required": [
                "status", "claims", "correction_note",
                "general_knowledge_note", "clarification_question", "media_refs",
            ],
            "properties": {
                "status": {"type": "string", "enum": [
                    "answered", "misconception_corrected",
                    "needs_clarification", "insufficient_evidence",
                ]},
                "claims": {"type": "array", "maxItems": 4, "items": claim},
                "correction_note": {"type": "string", "maxLength": 300},
                "general_knowledge_note": {"type": "string", "maxLength": 600},
                "clarification_question": {"type": "string", "maxLength": 300},
                "media_refs": media_refs_schema,
            },
        }
    return {"type": "object", "additionalProperties": False,
        "required": ["answer_form", "status", "claims"] if policy == "adaptive_answer" else ["status", "claims"],
        "properties": {**({"answer_form": {"type": "string", "enum": ["factoid", "explanation"]}}
                         if policy == "adaptive_answer" else {}),
                       "status": {"type": "string", "enum": ["answered", "insufficient_evidence"]},
                       "claims": {"type": "array", "maxItems": 1 if policy == "direct_answer" else 4 if policy == "step_by_step" else 3,
                                  "items": claim}}}


def validate_answer(raw, evidence, *, policy="baseline"):
    policy = _policy(policy)
    quote_enums = source_quote_enums(evidence) if policy == "source_quotes" else None
    if raw.get("finish_reason") != "stop":
        raise ValueError("generation_not_complete")
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 32768:
        raise ValueError("invalid_generation_text")
    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate JSON keys")
        return value
    try:
        value = json.loads(text, object_pairs_hook=unique_object)
    except (ValueError, TypeError):
        raise ValueError("invalid_answer_json") from None
    expected_keys = (
        {"status", "claims", "correction_note", "general_knowledge_note", "clarification_question", "media_refs"}
        if policy == "edu_tutor" else
        {"answer_form", "status", "claims"} if policy == "adaptive_answer" else {"status", "claims"}
    )
    allowed_statuses = (
        {"answered", "misconception_corrected", "needs_clarification", "insufficient_evidence"}
        if policy == "edu_tutor" else {"answered", "insufficient_evidence"}
    )
    if (not isinstance(value, dict) or set(value) != expected_keys
            or (policy == "adaptive_answer" and value.get("answer_form") not in {"factoid", "explanation"})
            or not isinstance(value["status"], str) or value["status"] not in allowed_statuses
            or not isinstance(value["claims"], list)
            or len(value["claims"]) > (6 if policy == "source_quotes" else
                                       4 if policy in {"step_by_step", "edu_tutor"} else
                                       1 if policy == "direct_answer" else 3)):
        raise ValueError("invalid_answer_schema")
    validated_media_refs = []
    returned_assets = []
    if policy == "edu_tutor":
        for field in ("correction_note", "general_knowledge_note", "clarification_question"):
            if not isinstance(value[field], str):
                raise ValueError("invalid_answer_schema")
        raw_media_refs = value["media_refs"]
        if not isinstance(raw_media_refs, list) or len(raw_media_refs) > 4:
            raise ValueError("invalid_media_ref")
        allowed_assets = _evidence_asset_map(evidence)
        for aid in raw_media_refs:
            if not isinstance(aid, str) or aid not in allowed_assets:
                raise ValueError("invalid_media_ref")
            if aid not in validated_media_refs:
                validated_media_refs.append(aid)
                returned_assets.append(copy.deepcopy(allowed_assets[aid]))
        corr = value["correction_note"].strip()
        gen_note = value["general_knowledge_note"].strip()
        clar = value["clarification_question"].strip()
        if len(corr) > 300 or len(gen_note) > 600 or len(clar) > 300:
            raise ValueError("invalid_answer_schema")
        if re.search(r"\[S\d+\]", gen_note):
            raise ValueError("general_knowledge_note_cannot_cite_sources")
        st = value["status"]
        if st == "answered":
            if not value["claims"]:
                raise ValueError("answer_status_claims_conflict")
            corr = ""
            clar = ""
        elif st == "misconception_corrected":
            if not value["claims"] or not corr:
                raise ValueError("answer_status_claims_conflict")
            clar = ""
        elif st == "needs_clarification":
            if value["claims"] or not clar:
                raise ValueError("answer_status_claims_conflict")
            corr = ""
            gen_note = ""
            validated_media_refs = []
            returned_assets = []
        else:
            if value["claims"]:
                raise ValueError("answer_status_claims_conflict")
            corr = ""
            gen_note = ""
            clar = ""
            validated_media_refs = []
            returned_assets = []
    elif (value["status"] == "answered") != bool(value["claims"]):
        raise ValueError("answer_status_claims_conflict")
    answer_form_fallback = False
    if policy == "adaptive_answer" and value["answer_form"] == "factoid" and len(value["claims"]) > 1:
        value["answer_form"] = "explanation"
        answer_form_fallback = True
    by_id = {e["id"]: e for e in evidence}
    claims = []
    duplicate_citations = 0
    for claim in value["claims"]:
        if (not isinstance(claim, dict) or set(claim) != {"text", "evidence"}
                or not isinstance(claim["text"], str) or not claim["text"].strip()
                or len(claim["text"]) > 1600 or not isinstance(claim["evidence"], list)
                or not 1 <= len(claim["evidence"]) <= 2):
            raise ValueError("invalid_claim_schema")
        citations = []
        seen_citations = set()
        for cite in claim["evidence"]:
            if (not isinstance(cite, dict) or set(cite) not in ({"id"}, {"id", "quote"})
                    or not isinstance(cite["id"], str) or cite["id"] not in by_id
                    or ("quote" in cite and (not isinstance(cite["quote"], str) or not 3 <= len(cite["quote"]) <= (512 if policy in {"baseline", "question_focused"} else 160)))):
                raise ValueError("invalid_citation_schema")
            if policy in {"focused_quotes", "source_quotes"} and "quote" not in cite:
                raise ValueError("source_quote_required" if policy == "source_quotes" else "focused_quote_required")
            if policy == "source_quotes" and cite["quote"] not in quote_enums[cite["id"]]:
                raise ValueError("citation_quote_not_in_source_enum")
            if "quote" in cite:
                mapped, scope = quote_spans(by_id[cite["id"]], cite["quote"]), "exact_quote"
            else:
                record = by_id[cite["id"]]["record"]
                mapped = [{"source_id": record["source_id"], "start": s["source_start"], "end": s["source_end"]}
                          for s in record["source_spans"]]
                if not mapped:
                    raise ValueError("citation_quote_lacks_source_mapping")
                scope = "context_item"
            key = (cite["id"], cite.get("quote"))
            if key in seen_citations:
                duplicate_citations += 1
                continue
            seen_citations.add(key)
            citations.append({**cite, "source_spans": mapped, "citation_scope": scope})
        if policy == "adaptive_answer" and value["answer_form"] == "factoid":
            if len(claim["text"].split()) > 15 or not any(
                    claim["text"] in by_id[cite["id"]]["text"] for cite in claim["evidence"]):
                value["answer_form"] = "explanation"
                answer_form_fallback = True
        claim_text = (
            normalize_latex_delimiters(claim["text"])
            if policy in {"edu_tutor", "step_by_step"} else claim["text"]
        )
        claims.append({"text": claim_text, "evidence": citations})
    adaptive_fields = ({"answer_form": value["answer_form"],
                        "answer_form_fallback": answer_form_fallback}
                       if policy == "adaptive_answer" else {})
    rendered_claims = "\n".join(c["text"] + " " + " ".join(f"[{e['id']}]" for e in c["evidence"]) for c in claims)
    edu_fields = {}
    if policy == "edu_tutor":
        gen_note = normalize_latex_delimiters(gen_note)
        edu_fields = {
            "correction_note": corr,
            "general_knowledge_note": gen_note,
            "clarification_question": clar,
            "has_general_knowledge": bool(gen_note),
            "media_refs": validated_media_refs,
            "returned_assets": returned_assets,
        }
        if value["status"] == "needs_clarification":
            rendered = clar
        else:
            parts = []
            if value["status"] == "misconception_corrected" and corr:
                parts.append(f"[Đính chính hiểu lầm]: {corr}")
            if rendered_claims:
                parts.append(rendered_claims)
            if gen_note:
                parts.append(f"[Kiến thức chung bổ sung - không trích từ tài liệu lớp]: {gen_note}")
            rendered = "\n".join(parts)
    else:
        rendered = rendered_claims
    return {"version": answer_version(policy), "status": value["status"], "claims": claims,
            **adaptive_fields, **edu_fields,
        "answer": rendered,
        "citation_location_verified": True, "semantic_grounding_verified": False,
        "duplicate_citations_removed": duplicate_citations,
        "raw_response_sha256": hashlib.sha256(text.encode()).hexdigest()}
