import copy
import functools
import inspect
import json
import math
import re
import time
from collections.abc import Callable
from hashlib import sha256
from threading import Event
from typing import Literal
from uuid import UUID

from rag.chunking.chunk_views import eligible_with_context, materialize
from rag.citations.evidence_sanitizer import quarantine_suspicious_evidence
from rag.embedding.http_embedding import embedding_deadline
from rag.generation.pipeline import GenerationCancelled, GenerationUnavailable
from rag.generation.openai_compatible import stream_token_sink
from rag.generation.policy.config import TutorConfig, sanitize_class_context, tutor_pronouns
from rag.generation.runtime.deadline import DeadlineExceeded, deadline_scope
from rag.generation.runtime.scheduler import SchedulerBusy
from rag.generation.tasks.qa.condense import DIRECTIVES, condense, route, should_condense
from rag.generation.tasks.qa.expand import evidence_followup, expand_query
from rag.generation.tasks.qa.quick import answer_quick, refusal
from rag.generation.tasks.qa.recap import answer_recap
from rag.generation.tasks.qa.render import REFUSAL_NOTICE, render_answer
from rag.generation.tasks.qa.step import (
    StepSession,
    check_step,
    check_step_v2,
    request_hint_v2,
    start_session,
    start_session_v2,
)
from rag.generation.tasks.qa.synthesize import synthesize_multidoc
from rag.indexing.qdrant_store import PrefetchedDenseBackend, _vector_cache_key
from rag.packing.need_coverage import pack_need_coverage
from rag.retrieval.global_summary import is_global_summary_query, select_global_summary_records
from rag.retrieval.multidoc_select import is_multidoc_synthesis_query, select_multidoc_evidence
from rag.retrieval.multihop import (
    check_branch_coverage,
    deterministic_sub_queries,
    is_exercise_query,
    needs_bridge_check,
    needs_llm_decompose,
    needs_query_normalization,
    query_anchor_terms,
)
from rag.search.retrieval_lexical import global_bm25_rank, global_bm25_rank_with_meta
from rag.search.retrieval_plan import SearchRequest, has_anaphoric_reference, make_plan
from rag.serving.cache_quota import build_answer_cache_key
from rag.serving.circuit_breaker import CircuitOpenError
from rag.visual import generate_visual_widget
from sqlalchemy import select

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import error_fields, logger
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.corpora import active_corpora, mark_retriever_error
from app.modules.indexing.generations import IndexingRunRepository
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.tutor.canonical_fallback import (
    fit_quotable_evidence,
    fuse_multi_query_records,
    fuse_ranked_lists,
    interleave_multi_query_records,
    rank_canonical_scope,
)
from app.modules.knowledge_graph import build_tutor_support_context
from app.modules.tutor.citations import _canonical_records_for, locate_citations  # noqa: F401
from app.modules.tutor.compaction import memory_is_valid
from app.modules.tutor.figure_reading import PROMPT_VERSION as FIGURE_READING_PROMPT_VERSION
from app.modules.tutor.models import TutorMode
from app.modules.tutor.reading_anchor import (
    ReadingAnchor,
    _record_page,
    build_ambiguous_ref_clarification,
    build_out_of_range_page_notice,
    collect_structural_ref_matches,
    extract_explicit_page,
    extract_reading_anchor,
    extract_structural_ref,
    has_local_deictic_ref,
    is_underspecified_structural_query,
    local_anchor_records,
)
from app.modules.tutor.reranking import (
    _rerank_candidates_with_status,
    _rerank_texts,  # noqa: F401
    _score_groups_with_status,
    select_dynamic_topk,
)
from app.modules.tutor.scope_gate import (
    ScopeDecision,
    filter_relevant_evidence,
    route_turn_scope,
)
from app.modules.tutor.routing import (
    _CLARIFY_RE,  # noqa: F401
    _CONCEPTUAL_RE,
    _CONCRETE_EXPR_RE,  # noqa: F401
    _EXERCISE_RE,  # noqa: F401
    _META_DIRECT_RE,  # noqa: F401
    _METHOD_ONLY_RE,  # noqa: F401
    _NEXT_OR_HINT_RE,  # noqa: F401
    _OUT_OF_SCOPE_DIRECT_RE,  # noqa: F401
    _SAFETY_BLOCKED_RE,  # noqa: F401
    _SOLVE_VERB_RE,  # noqa: F401
    _classify_direct_intent,
    _detect_pedagogical_directive,
    _is_clarify_question,
    _is_concrete_exercise,
    _is_conversation_recap_question,
    _is_hint_request_in_step,
    infer_hint_stage,
    _is_method_question,
    _is_safety_blocked,
    _is_social_ack,
    _needs_soft_session_router,
    _needs_turn1_router,
    _prefers_explanation_over_steps,
)
from app.modules.tutor.service import step_session_sources_allowed
from app.modules.tutor.soft_landing import (
    _DISTINCTIVE_TOKEN_RE,  # noqa: F401
    _QUESTION_STOPWORDS,  # noqa: F401
    _SOFT_LANDING_TEXT,  # noqa: F401
    _TOC_DOTS_RE,  # noqa: F401
    _build_soft_landing_pointer,
    _content_terms,  # noqa: F401
    _distinctive_tokens,  # noqa: F401
)
from app.modules.tutor.streaming import TurnResult
from app.runtime.rag_runtime import RagRuntime

Operation = Literal["ASK", "CHECK", "HINT", "REVEAL"]
_DEFAULT_GLOBAL_BM25_RANK = global_bm25_rank
_STEP_FALLBACK_ERRORS = frozenset(
    {
        "generation_not_complete",
        "schema_violation",
        "meta_step_rejected",
        "hint_leaks_step_result",
        "step_without_evidence",
        "evidence_not_quotable",
        "citation_id_not_in_evidence",
    }
)
_STEP_CONFIG_KEYS = (
    "allow_general_knowledge",
    "hint_reveal_after",
    "allow_solution_reveal",
    "guidance_level",
)


def _budget_timeout(deadline: float, cap: float = 10.0) -> float | None:
    """Slot wait for an *optional* step, or ``None`` when the turn cannot afford it.

    Callers must check for ``None`` and skip the step; never pass the result
    straight to a model call (``None`` would mean an unbounded slot wait).
    """
    remaining = deadline - time.monotonic()
    if remaining <= 2.5:
        return None
    return max(1.0, min(cap, remaining))


_INDEX_INTEGRITY_ERROR_TOKENS = (
    "canary",
    "query encoder profile",
    "duplicate ids",
    "broken parent/child",
    "corrupt",
    "dimension",
    "sha256",
    "manifest",
    "projection",
)


def _retrieval_outage_errors() -> tuple[type[BaseException], ...]:
    """Failures of the services retrieval depends on (embedding, Qdrant, S3, Redis).

    A turn meeting one falls back to searching the canonical text instead of failing.
    """
    errors: list[type[BaseException]] = [OSError, RuntimeError]
    try:
        import httpx

        errors.append(httpx.HTTPError)
    except ImportError:  # pragma: no cover
        pass
    try:
        from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

        errors += [ResponseHandlingException, UnexpectedResponse]
    except ImportError:  # pragma: no cover
        pass
    try:
        from botocore.exceptions import BotoCoreError, ClientError

        errors += [BotoCoreError, ClientError]
    except ImportError:  # pragma: no cover
        pass
    try:
        from redis.exceptions import RedisError

        errors.append(RedisError)
    except ImportError:  # pragma: no cover
        pass
    return tuple(errors)


_RETRIEVAL_OUTAGE_ERRORS = _retrieval_outage_errors()


def _is_retrieval_outage(exc: BaseException) -> bool:
    # PermissionError (revoked access) is an OSError but must still stop the turn.
    return isinstance(exc, _RETRIEVAL_OUTAGE_ERRORS) and not isinstance(
        exc, (PermissionError, SchedulerBusy)
    )


def _is_index_integrity_error(exc: ValueError) -> bool:
    msg = str(exc).casefold()
    if "reranker" in msg or "configuration" in msg:
        return False
    return any(token in msg for token in _INDEX_INTEGRITY_ERROR_TOKENS)


def _meta_reply_text(grade: int | None) -> str:
    assistant_p, _ = tutor_pronouns(grade)
    if assistant_p == "Lumi":
        return (
            "Lumi là Trợ lý học tập của lớp. Em có thể đặt câu hỏi về tài liệu của lớp "
            "hoặc chọn chế độ hướng dẫn từng bước để luyện giải bài tập nhé."
        )
    return (
        "Mình là Trợ lý học tập Lumi. Bạn có thể đặt câu hỏi về tài liệu của lớp "
        "hoặc chọn chế độ hướng dẫn từng bước để luyện giải bài tập."
    )


def _social_reply_text(grade: int | None) -> str:
    assistant_p, _ = tutor_pronouns(grade)
    if assistant_p == "Lumi":
        return (
            "Không có gì đâu em! Em cứ hỏi tiếp bất kỳ phần nào chưa rõ trong tài liệu của lớp "
            "hoặc chọn chế độ hướng dẫn từng bước để luyện thêm nhé."
        )
    return (
        "Không có gì đâu bạn! Bạn cứ hỏi tiếp phần nào chưa rõ trong tài liệu của lớp "
        "hoặc chuyển sang chế độ hướng dẫn từng bước để luyện thêm nhé."
    )


def _wait_timeout(deadline: float, cap: float = 10.0) -> float:
    """Slot wait for a *required* model call; always finite.

    The pipeline also enforces the absolute turn deadline (``deadline_scope``),
    so inference, retries and judges stop when the turn budget is spent.
    """
    return max(0.0, min(cap, deadline - time.monotonic()))


def _seed_char_span(rec: dict, seed_order: list[str], retriever) -> tuple[int, int] | None:
    if retriever is None or not isinstance(getattr(retriever, "children", None), dict):
        return None
    rec_cids = set(rec.get("child_ids") or ())
    if not rec_cids:
        return None
    seed_cid = next((cid for cid in seed_order if cid in rec_cids), None)
    if seed_cid is None:
        return None
    seed_child = retriever.children.get(seed_cid)
    if not isinstance(seed_child, dict):
        return None
    seed_spans = [
        s for s in (seed_child.get("source_spans") or ())
        if isinstance(s, dict) and type(s.get("source_start")) is int and type(s.get("source_end")) is int
    ]
    rec_spans = [
        s for s in (rec.get("source_spans") or ())
        if isinstance(s, dict)
        and type(s.get("start")) is int
        and type(s.get("end")) is int
        and type(s.get("source_start")) is int
        and type(s.get("source_end")) is int
    ]
    if not seed_spans or not rec_spans:
        return None
    char_starts: list[int] = []
    char_ends: list[int] = []
    for ss in seed_spans:
        sa, sb = ss["source_start"], ss["source_end"]
        for rs in rec_spans:
            ov_a = max(sa, rs["source_start"])
            ov_b = min(sb, rs["source_end"])
            if ov_a < ov_b:
                char_starts.append(rs["start"] + (ov_a - rs["source_start"]))
                char_ends.append(rs["start"] + (ov_b - rs["source_start"]))
    if not char_starts:
        return None
    text_len = len(rec.get("text", ""))
    c_start, c_end = min(char_starts), max(char_ends)
    return (c_start, c_end) if 0 <= c_start < c_end <= text_len else None


def _attach_trace_arms(items: list[dict], response: dict, *, retriever=None) -> list[dict]:
    trace = response.get("trace")
    ctx = response.get("context")
    seed_order = [
        cid for cid in ((ctx.get("seed_child_ids") if isinstance(ctx, dict) else None) or ())
        if isinstance(cid, str)
    ]
    arm_map: dict[str, set[str]] = {}
    dense_map: dict[str, float] = {}
    rerank_map: dict[str, float] = {}
    if isinstance(trace, dict):
        passes = trace.get("passes") or ()
        if passes and isinstance(passes[-1], dict):
            last_pass = passes[-1]
            if not seed_order:
                seed_order = [
                    cid for cid in (last_pass.get("primary_seeds") or ()) if isinstance(cid, str)
                ]
            for rrow in last_pass.get("ranked") or ():
                if not isinstance(rrow, dict) or not isinstance(rrow.get("id"), str):
                    continue
                rr_val = rrow.get("reranker_score")
                if isinstance(rr_val, (int, float)) and not isinstance(rr_val, bool) and math.isfinite(rr_val):
                    prev_rr = rerank_map.get(rrow["id"])
                    if prev_rr is None or float(rr_val) > prev_rr:
                        rerank_map[rrow["id"]] = float(rr_val)
            rows = last_pass.get("fused") or last_pass.get("ranked") or ()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                    continue
                row_arms: set[str] = set()
                for m in row.get("matches") or ():
                    if not isinstance(m, dict):
                        continue
                    arm_name = m.get("arm")
                    if isinstance(arm_name, str):
                        row_arms.add(arm_name)
                        if (
                            arm_name == "dense"
                            and m.get("query_index") == 0
                            and isinstance(m.get("score"), (int, float))
                            and not isinstance(m.get("score"), bool)
                            and math.isfinite(m["score"])
                        ):
                            prev = dense_map.get(row["id"])
                            val = float(m["score"])
                            if prev is None or val > prev:
                                dense_map[row["id"]] = val
                if row_arms:
                    arm_map[row["id"]] = row_arms

    ret_identity = getattr(retriever, "identity", None) if retriever is not None else None
    compat_id = (
        ret_identity.get("compatibility_profile_id")
        if isinstance(ret_identity, dict) and isinstance(ret_identity.get("compatibility_profile_id"), str)
        else None
    )
    if not arm_map and not dense_map and not rerank_map and not compat_id and not seed_order:
        return items

    enriched: list[dict] = []
    for rec in items:
        cids = rec.get("child_ids") or (
            [rec["id"]] if isinstance(rec.get("id"), str) else [rec.get("chunk_id")]
        )
        arms: set[str] = set(rec.get("_retrieval_arms") or ())
        dense_best: float | None = None
        rerank_best: float | None = None
        for cid in cids:
            if not isinstance(cid, str):
                continue
            if cid in arm_map:
                arms |= arm_map[cid]
            if cid in dense_map and (dense_best is None or dense_map[cid] > dense_best):
                dense_best = dense_map[cid]
            if cid in rerank_map and (rerank_best is None or rerank_map[cid] > rerank_best):
                rerank_best = rerank_map[cid]
        updates: dict = {}
        if arms:
            updates["_retrieval_arms"] = sorted(arms)
        if dense_best is not None:
            updates["_dense_score"] = dense_best
        if rerank_best is not None:
            updates["_rerank_score"] = rerank_best
        if compat_id:
            updates["_compat_profile_id"] = compat_id
        seed_span = _seed_char_span(rec, seed_order, retriever)
        if seed_span is not None:
            updates["_seed_char_span"] = seed_span
        enriched.append({**rec, **updates} if updates else rec)
    return enriched


def _truncate_problem(text: str, limit: int = 600) -> str:
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    cut = clean.rfind(" ", 0, limit)
    return clean[:cut].rstrip() if cut > limit // 2 else clean[:limit]


def _recent_history_context(
    history: list[dict[str, str]] | None, *, max_turns: int = 8, max_chars: int = 240
) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for turn in history[-max_turns:]:
        role = turn.get("role")
        content = " ".join(str(turn.get("content", "")).split())
        if not content or role not in ("user", "assistant"):
            continue
        if len(content) > max_chars:
            content = content[: max_chars - 1].rstrip() + "…"
        speaker = "Học sinh" if role == "user" else "Trợ lý"
        lines.append(f"{speaker}: {content}")
    if not lines:
        return ""
    return "Hội thoại gần đây:\n" + "\n".join(lines)


_STEP_VIEW_KEYS = (
    "state",
    "step",
    "total_steps",
    "allow_solution_reveal",
    "valid_attempts",
    "hint_reveal_after",
    "attempts_until_reveal",
    "can_reveal_solution",
)


def _public_step_view(step_session: StepSession) -> dict:
    view = step_session.public_view()
    return {key: view[key] for key in _STEP_VIEW_KEYS if key in view}


def _attach_preserved_step(rendered: dict, step_session: StepSession | None) -> dict:
    if step_session is None:
        return rendered
    rendered["step"] = _public_step_view(step_session)
    planned_sources = step_session.plan.get("_ai_sources")
    if isinstance(planned_sources, list) and planned_sources:
        existing = set(rendered.get("_required_sources") or ())
        rendered["_required_sources"] = sorted(existing | set(planned_sources))
    return rendered


def _render(value: dict) -> dict:
    return render_answer(value, lambda _source, _spans: None)


def _availability_reason(exc: Exception) -> str:
    if isinstance(exc, DeadlineExceeded):
        return "deadline_exceeded"
    if isinstance(exc, SchedulerBusy):
        return "generator_busy"
    if isinstance(exc, CircuitOpenError):
        return "generator_unavailable"
    return "generator_unavailable"


_PINNED_REF_RE = re.compile(
    r"(?:\b(?:câu|ý|phần|mục)\s*(?:[a-e]|tiếp(?:\s+theo)?|trên|này|đó|nào)\b"
    r"|\b(?:bài|đề)\s+(?:trên|này|đó|vừa\s+nêu)\b"
    r"|\bđề\s+bài\b|\blàm\s+tiếp\b|\bcâu\s+[a-e]\s*[?.!]*$)",
    re.IGNORECASE,
)


def _references_pinned_problem(question: str) -> bool:
    return bool(isinstance(question, str) and question.strip() and _PINNED_REF_RE.search(question))


def _optional_kwargs(fn: Callable, **extra) -> dict:
    filtered = {k: v for k, v in extra.items() if v is not None}
    if not filtered:
        return {}
    params = inspect.signature(fn).parameters
    accepts_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var:
        return filtered
    return {k: v for k, v in filtered.items() if k in params}


def _optional_subject_kwargs(fn: Callable, subject_hint: str | None) -> dict[str, str]:
    return _optional_kwargs(fn, subject_hint=subject_hint)


def _can_run_evidence_followup(turn_started: float, deadline: float, budget_seconds: float) -> bool:
    elapsed = time.perf_counter() - turn_started
    remaining = deadline - time.monotonic()
    return elapsed <= budget_seconds * 0.45 and remaining >= min(8.0, budget_seconds * 0.35)


def _fit_evidence(
    records: list[dict],
    *,
    question: str = "",
    sentence_ids: bool = False,
    runtime_metrics=None,
    surface: str = "tutor",
) -> list[dict]:
    params = inspect.signature(fit_quotable_evidence).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw or "sentence_ids" in params:
        fitted = fit_quotable_evidence(records, question=question, sentence_ids=sentence_ids)
    else:
        fitted = fit_quotable_evidence(records, question=question)
    safe_items, quarantined = quarantine_suspicious_evidence(fitted)
    if quarantined:
        if callable(getattr(runtime_metrics, "record_quarantine", None)):
            for item in quarantined:
                warnings = item.get("source_warnings") or ("indirect_prompt_injection_suspected",)
                for warning in warnings:
                    runtime_metrics.record_quarantine(surface, str(warning))
        logger.warning(
            "tutor_evidence_quarantined count=%s",
            len(quarantined),
        )
    return safe_items


def _with_figure_readings(
    evidence: list[dict],
    figure_reader: Callable[[list[dict], str], list[dict]],
    question: str,
    *,
    sentence_ids: bool,
    runtime_metrics=None,
) -> list[dict]:
    """Evidence plus machine readings of the figures it refers to (BUSINESS_RULES C7).

    Each reading follows the first passage, is re-fitted with the rest under the same
    quote budgets and goes through the same injection quarantine as document text. Any
    failure keeps the text evidence unchanged.
    """
    try:
        readings = figure_reader(evidence, question)
    except Exception as exc:  # noqa: BLE001 - figure reading is optional for a turn.
        logger.warning("tutor_figure_reading_failed", extra=error_fields(exc))
        return evidence
    if not readings:
        return evidence
    records = [item["record"] for item in evidence if isinstance(item.get("record"), dict)]
    if len(records) != len(evidence):
        return evidence
    merged = [*records[:1], *readings, *records[1:]]
    try:
        fitted = _fit_evidence(
            merged,
            question=question,
            sentence_ids=sentence_ids,
            runtime_metrics=runtime_metrics,
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("tutor_figure_reading_fit_failed", extra=error_fields(exc))
        return evidence
    if not any(item.get("record", {}).get("figure_reading") for item in fitted):
        return evidence
    return fitted


def _call_retrieve(
    retriever,
    request: SearchRequest,
    *,
    authorize,
    query_vector_cache: dict,
    skip_rerank: bool,
    include_trace: bool,
    soft_deadline_ms: float | None = None,
    dense_backend=None,
    expand_shorthand: bool = False,
    subject_hint: str | None = None,
) -> dict:
    params = inspect.signature(retriever.retrieve).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict = {"authorize": authorize}
    optional = {
        "query_vector_cache": query_vector_cache,
        "skip_rerank": skip_rerank,
        "include_trace": include_trace,
    }
    if soft_deadline_ms is not None and soft_deadline_ms > 0:
        optional["soft_deadline_ms"] = soft_deadline_ms
    if dense_backend is not None:
        optional["dense_backend"] = dense_backend
    if expand_shorthand:
        optional["expand_shorthand"] = True
    if subject_hint:
        optional["subject_hint"] = subject_hint
    for name, value in optional.items():
        if accepts_var_kw or name in params:
            kwargs[name] = value
    return retriever.retrieve(request, **kwargs)


def _prefetch_qdrant_backend(
    database: Database,
    runtime: RagRuntime,
    active: list[tuple[ActiveGrant, object]],
    *,
    question: str,
    context_hint: str,
    expand_shorthand: bool,
    subject_hint: str | None = None,
    groups: dict,
    group_caches: dict,
    group_profiles: dict,
) -> PrefetchedDenseBackend | None:
    qdrant = runtime.qdrant_index() if callable(getattr(runtime, "qdrant_index", None)) else None
    if qdrant is None or not active or not hasattr(database, "SessionLocal"):
        return None
    authorized_vids = [grant.source_id for grant, _ in active]
    # Versions are read from the generation of the run that serves them (blue/green).
    version_generations = IndexingRunRepository(database.SessionLocal).version_generations(
        authorized_vids
    )
    vids_by_generation: dict[str, list[str]] = {}
    for vid in authorized_vids:
        gen = version_generations.get(str(vid))
        if gen is not None:
            vids_by_generation.setdefault(gen, []).append(str(vid))
    if not vids_by_generation:
        return None
    chunk_to_version = {
        cid: ch["source_id"]
        for _, ret in active
        for cid, ch in (getattr(ret, "children", None) or {}).items()
        if isinstance(ch, dict) and ch.get("source_id")
    }
    max_depth = min(
        200,
        max(
            getattr(getattr(r, "config", None), "recall_per_arm", 20)
            * (2 if getattr(getattr(r, "config", None), "enable_recovery", True) else 1)
            for _, r in active
        ),
    )
    prefetched_map: dict[str, list[tuple[str, float]]] = {}
    unique_qvecs: dict[str, object] = {}
    for cid_key, group in groups.items():
        rep_ret = group[0][1]
        rep_cfg = getattr(rep_ret, "config", None)
        if rep_cfg is None or "dense" not in rep_cfg.arms or not hasattr(rep_ret, "_query_vector"):
            continue
        g_cache = group_caches[cid_key]
        plan = make_plan(
            SearchRequest(question, context_hint=context_hint),
            decompose_comparisons=rep_cfg.decompose_comparisons,
            accent_fallback=rep_cfg.accent_fallback,
            expand_shorthand=expand_shorthand,
            subject_hint=subject_hint,
        )
        raw_queries = plan.get("raw_queries") or plan["queries"]
        for q_text, raw_q in zip(plan["queries"], raw_queries):
            try:
                qvec = (
                    rep_ret._query_vector_for(q_text, raw_q, g_cache)
                    if hasattr(rep_ret, "_query_vector_for")
                    else rep_ret._query_vector(q_text, g_cache)
                )
            except ValueError:
                break
            except Exception as exc:
                if not _is_retrieval_outage(exc):
                    raise
                return None  # Embedding outage: no prefetch; retrieval falls back per grant.
            unique_qvecs.setdefault(_vector_cache_key(qvec), qvec)
        pids = group_profiles.get(cid_key, ())
        if len(pids) > 1:
            by_q = {
                k[1]: vec
                for k, vec in g_cache.items()
                if isinstance(k, tuple) and len(k) == 2
            }
            for q_str, vec in by_q.items():
                for pid in pids:
                    g_cache.setdefault((pid, q_str), vec)

    if not unique_qvecs:
        return None
    runtime_metrics = getattr(runtime, "metrics", None)
    try:
        for vkey, qvec in unique_qvecs.items():
            merged: dict[str, float] = {}
            for gen, vids in vids_by_generation.items():
                # Per-version depth: every granted document keeps its own dense hits.
                for cid, score in qdrant.search_grouped(
                    generation_id=gen,
                    query_vector=qvec,
                    document_version_ids=vids,
                    limit=max_depth,
                    per_version=True,
                ):
                    if cid not in merged or score > merged[cid]:
                        merged[cid] = score
            prefetched_map[vkey] = sorted(merged.items(), key=lambda item: (-item[1], item[0]))
    except Exception as exc:
        if not (isinstance(exc, ValueError) or _is_retrieval_outage(exc)):
            raise
        if hasattr(runtime_metrics, "record_qdrant_prefetch"):
            runtime_metrics.record_qdrant_prefetch("error")
        return None
    if hasattr(runtime_metrics, "record_qdrant_prefetch"):
        runtime_metrics.record_qdrant_prefetch("ok")
    return PrefetchedDenseBackend(
        prefetched_map,
        generation_id=next(iter(vids_by_generation)),
        encoder_profile_id="prefetched",
        chunk_to_version=chunk_to_version,
        fallback=qdrant.multi_backend(
            version_to_generation=version_generations, encoder_profile_id="prefetched"
        ),
    )


def _profile_keys(retriever) -> tuple[str | None, str | None]:
    identity = getattr(retriever, "identity", None)
    if not isinstance(identity, dict):
        return None, None
    pid = identity.get("profile_id")
    cid = identity.get("compatibility_profile_id") or pid
    return cid, pid


def _attach_global_bm25_hits(
    active: list[tuple[ActiveGrant, object]],
    indexed_sources: set[str],
    question: str,
    existing_ranked: list[list[dict]],
) -> list[dict]:
    entries: list[tuple[str, object, set[str]]] = []
    retrievers_by_source: dict[str, object] = {}
    for grant, retriever in active:
        if grant.source_id not in indexed_sources:
            continue
        children = getattr(retriever, "children", None)
        if not hasattr(retriever, "_lexical_index") or not isinstance(children, dict):
            continue
        allowed = {cid for cid, ch in children.items() if ch.get("source_id") == grant.source_id}
        if not allowed:
            continue
        entries.append((grant.source_id, retriever, allowed))
        retrievers_by_source[grant.source_id] = retriever
    if len(entries) <= 1:
        return []
    if global_bm25_rank is not _DEFAULT_GLOBAL_BM25_RANK:
        hits = global_bm25_rank(entries, question, limit=12)
        folded_used = False
    else:
        hits, bm25_meta = global_bm25_rank_with_meta(entries, question, limit=12)
        folded_used = bool(bm25_meta.get("fold_accents_used"))
    if not hits:
        return []

    lex_arm_name = "lexical_accent_fallback" if folded_used else "lexical"
    existing_by_cid: dict[tuple[str, str], dict] = {}
    existing_arms_by_cid: dict[tuple[str, str], set[str]] = {}
    for records in existing_ranked:
        for rec in records:
            sid = rec.get("source_id")
            if not isinstance(sid, str):
                continue
            arms = {a for a in (rec.get("_retrieval_arms") or ()) if isinstance(a, str)}
            cids = rec.get("child_ids") or ([rec["id"]] if isinstance(rec.get("id"), str) else [])
            for cid in cids:
                if not isinstance(cid, str):
                    continue
                if arms:
                    existing_arms_by_cid.setdefault((sid, cid), set()).update(arms)
                prev = existing_by_cid.get((sid, cid))
                if prev is None or len(rec.get("child_ids") or ()) > len(prev.get("child_ids") or ()):
                    existing_by_cid[(sid, cid)] = rec

    packing_allowed_by_sid: dict[str, set[str]] = {}

    def _packing_allowed(sid: str, retriever) -> set[str] | None:
        if sid in packing_allowed_by_sid:
            return packing_allowed_by_sid[sid]
        parents = getattr(retriever, "parents", None)
        children = getattr(retriever, "children", None)
        if not isinstance(parents, dict) or not isinstance(children, dict) or not parents:
            return None
        scope_ids = {
            cid for cid, ch in children.items()
            if ch.get("source_id") == sid and (ch.get("retrieval_eligible") or ch.get("context_eligible"))
        }
        allowed_set = eligible_with_context(children, parents, scope_ids)
        packing_allowed_by_sid[sid] = allowed_set
        return allowed_set

    out: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    for source_id, cid, _score in hits:
        retriever = retrievers_by_source.get(source_id)
        if retriever is None:
            continue
        existing_rec = existing_by_cid.get((source_id, cid))
        if existing_rec is not None:
            dedup_key = (source_id, str(existing_rec.get("id") or cid))
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            merged_arms = sorted(
                existing_arms_by_cid.get((source_id, cid), set())
                | set(existing_rec.get("_retrieval_arms") or ())
                | {lex_arm_name}
            )
            out.append({**existing_rec, "_retrieval_arms": merged_arms})
            continue

        child = retriever.children.get(cid)
        if not isinstance(child, dict) or child.get("source_id") != source_id or not child.get("text"):
            continue
        rec: dict = {
            "id": cid,
            "level": "child",
            "source_id": source_id,
            "section_path": list(child.get("section_path") or ()),
            "context_path": list(child.get("context_path") or child.get("section_path") or ()),
            "text": child["text"],
            "search_text": child.get("search_text") or child["text"],
            "source_spans": [dict(s) for s in (child.get("source_spans") or ())],
            "child_ids": [cid],
            "_retrieval_arms": sorted(existing_arms_by_cid.get((source_id, cid), set()) | {lex_arm_name}),
        }
        for opt_key in ("parent_id", "parent_start", "parent_end", "page"):
            if opt_key in child:
                rec[opt_key] = child[opt_key]
        if child.get("quality_warnings"):
            rec["source_quality_warnings"] = list(child["quality_warnings"])
        ret_identity = getattr(retriever, "identity", None)
        if isinstance(ret_identity, dict) and isinstance(ret_identity.get("compatibility_profile_id"), str):
            rec["_compat_profile_id"] = ret_identity["compatibility_profile_id"]
        allowed_set = _packing_allowed(source_id, retriever)
        if allowed_set is not None and child.get("context_refs"):
            view = materialize(rec, retriever.children, retriever.parents, allowed_set)
            if view is None:
                continue
            rec = view
        out.append(rec)
    return out


def _embedding_bounded_by_deadline(fn):
    """Run ``fn`` with every embedding request capped by its ``deadline`` argument."""

    @functools.wraps(fn)
    def wrapper(*args, deadline: float | None = None, **kwargs):
        with embedding_deadline(deadline):
            return fn(*args, deadline=deadline, **kwargs)

    return wrapper


@_embedding_bounded_by_deadline
def _retrieve_records(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    context_hint: str = "",
    query_vector_cache: dict | None = None,
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora: Callable[[], list] | None = None,
    subject_hint: str | None = None,
    deadline: float | None = None,
    persist_query_vectors: bool = True,
    _metrics: dict | None = None,
) -> list[dict]:
    ranked = []
    indexed_sources: set[str] = set()
    caller_cache = query_vector_cache if query_vector_cache is not None else {}
    active = corpora() if corpora is not None else list(active_corpora(database, runtime, scope))
    active_source_ids = {grant.source_id for grant, _ in active}
    unindexed_canonical: dict[str, list[dict]] = {}
    for grant in scope.grants:
        if grant.source_id in active_source_ids:
            continue
        if cancelled.is_set():
            raise AppError(409)
        cached = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
        if cached:
            unindexed_canonical[grant.source_id] = cached
    has_unindexed = bool(unindexed_canonical)
    needs_global_fusion = len(active) > 1 or (len(active) == 1 and has_unindexed)
    reranker = (
        runtime.try_reranker()
        if needs_global_fusion and hasattr(runtime, "try_reranker")
        else (runtime.reranker() if needs_global_fusion else None)
    )
    single_rerank_status: str | None = None
    multi_rerank_status: str | None = None
    if (
        needs_global_fusion
        and reranker is None
        and hasattr(runtime, "has_reranker_config")
        and runtime.has_reranker_config()
    ):
        multi_rerank_status = "skipped_unavailable"

    groups: dict[str | None, list[tuple]] = {}
    group_profiles: dict[str | None, list[str]] = {}
    for grant, retriever in active:
        cid, pid = _profile_keys(retriever)
        groups.setdefault(cid, []).append((grant, retriever))
        if pid and pid not in group_profiles.setdefault(cid, []):
            group_profiles[cid].append(pid)

    hint = context_hint.strip()
    q_clean = question.strip()
    if hint and hint.casefold() != q_clean.casefold() and hint.casefold() not in q_clean.casefold():
        seed_queries = [question, f"{hint}\n{question}"]
    else:
        seed_queries = [question]

    group_caches: dict[str | None, dict] = {}
    group_before: dict[str | None, set] = {}
    for cid in groups:
        pids = group_profiles.get(cid, ())
        g_cache: dict = {}
        for pid in pids:
            for k, vec in caller_cache.items():
                if isinstance(k, tuple) and len(k) == 2 and k[0] == pid:
                    g_cache[k] = vec
        if pids and active:
            found_by_q: dict[str, object] = {}
            for pid in pids:
                for key, vec in runtime.get_query_vectors(pid, seed_queries).items():
                    g_cache.setdefault(key, vec)
                    if isinstance(key, tuple) and len(key) == 2:
                        found_by_q.setdefault(key[1], vec)
            for q_str, vec in found_by_q.items():
                for pid in pids:
                    g_cache.setdefault((pid, q_str), vec)
        group_caches[cid] = g_cache
        group_before[cid] = set(g_cache)

    expand_shorthand = bool(getattr(runtime.settings, "ai_shorthand_probe_enabled", True))
    prefetched_backend = _prefetch_qdrant_backend(
        database,
        runtime,
        active,
        question=question,
        context_hint=context_hint,
        expand_shorthand=expand_shorthand,
        subject_hint=subject_hint,
        groups=groups,
        group_caches=group_caches,
        group_profiles=group_profiles,
    )

    if len(active) == 1:
        grant, retriever = active[0]
        if cancelled.is_set():
            raise AppError(409)
        cid_key = _profile_keys(retriever)[0]
        g_cache = group_caches[cid_key]
        skip_single_rerank = bool(has_unindexed and reranker is not None)
        request = SearchRequest(
            question,
            context_hint=context_hint,
            scope_source_ids=frozenset({grant.source_id}),
        )
        allowed = {
            key
            for key, child in retriever.children.items()
            if child["source_id"] == grant.source_id
        }
        try:
            doc_soft_ms: float | None = None
            if deadline is not None:
                configured_soft = getattr(getattr(retriever, "config", None), "soft_deadline_ms", 10000.0)
                rem_ms = (deadline - time.monotonic()) * 1000.0 * 0.45
                doc_soft_ms = max(500.0, min(float(configured_soft), rem_ms))
            resp = _call_retrieve(
                retriever,
                request,
                authorize=lambda ids=allowed: ids,
                query_vector_cache=g_cache,
                skip_rerank=skip_single_rerank,
                include_trace=bool(getattr(runtime.settings, "ai_soft_landing_enabled", True)),
                soft_deadline_ms=doc_soft_ms,
                dense_backend=prefetched_backend,
                expand_shorthand=expand_shorthand,
                subject_hint=subject_hint,
            )
        except Exception as exc:
            if not (isinstance(exc, ValueError) or _is_retrieval_outage(exc)):
                raise
            if (
                isinstance(exc, ValueError)
                and _is_index_integrity_error(exc)
                and hasattr(runtime, "mark_index_needs_rebuild")
            ):
                mark_retriever_error(
                    database,
                    runtime,
                    grant,
                    reason="INDEX_RETRIEVER_ERROR",
                )
            if _metrics is not None:
                _metrics["fallback_used"] = True
        else:
            indexed_sources.add(grant.source_id)
            trace = resp.get("trace") or {}
            passes = trace.get("passes") or ()
            if passes and isinstance(passes[-1], dict):
                rr = (passes[-1].get("rerank") or {}).get("status")
                if rr and rr != "not_configured":
                    single_rerank_status = rr
            if (
                not skip_single_rerank
                and single_rerank_status is None
                and hasattr(runtime, "has_reranker_config")
                and runtime.has_reranker_config()
            ):
                single_rerank_status = "skipped_unavailable"
            if _metrics is not None:
                _metrics["truncated_queries"] = _metrics.get("truncated_queries", 0) + int(
                    trace.get("query_embeddings_truncated", 0) or 0
                )
            context = _attach_trace_arms(resp["context"]["items"], resp, retriever=retriever)
            ranked.append([record for record in context if record["source_id"] == grant.source_id])
    elif active:
        if prefetched_backend is None:
            for cid_key, group in groups.items():
                rep_ret = group[0][1]
                rep_cfg = getattr(rep_ret, "config", None)
                if (
                    rep_cfg is not None
                    and "dense" in rep_cfg.arms
                    and hasattr(rep_ret, "_query_vector")
                ):
                    g_cache = group_caches[cid_key]
                    plan = make_plan(
                        SearchRequest(question, context_hint=context_hint),
                        decompose_comparisons=rep_cfg.decompose_comparisons,
                        accent_fallback=rep_cfg.accent_fallback,
                        expand_shorthand=expand_shorthand,
                        subject_hint=subject_hint,
                    )
                    raw_queries = plan.get("raw_queries") or plan["queries"]
                    for q_text, raw_q in zip(plan["queries"], raw_queries):
                        try:
                            if hasattr(rep_ret, "_query_vector_for"):
                                rep_ret._query_vector_for(q_text, raw_q, g_cache)
                            else:
                                rep_ret._query_vector(q_text, g_cache)
                        except ValueError:
                            break
                    pids = group_profiles.get(cid_key, ())
                    if len(pids) > 1:
                        by_q = {
                            k[1]: vec
                            for k, vec in g_cache.items()
                            if isinstance(k, tuple) and len(k) == 2
                        }
                        for q_str, vec in by_q.items():
                            for pid in pids:
                                g_cache.setdefault((pid, q_str), vec)

        def _retrieve_one(grant: ActiveGrant, retriever, g_cache: dict):
            if cancelled.is_set():
                raise AppError(409)
            local_cache = dict(g_cache)
            request = SearchRequest(
                question,
                context_hint=context_hint,
                scope_source_ids=frozenset({grant.source_id}),
            )
            allowed = {
                key
                for key, child in retriever.children.items()
                if child["source_id"] == grant.source_id
            }
            doc_soft_ms: float | None = None
            if deadline is not None:
                configured_soft = getattr(getattr(retriever, "config", None), "soft_deadline_ms", 10000.0)
                rem_ms = (deadline - time.monotonic()) * 1000.0 * 0.45
                doc_soft_ms = max(500.0, min(float(configured_soft), rem_ms))
            with embedding_deadline(deadline):  # pool threads do not inherit the caller's
                resp = _call_retrieve(
                    retriever,
                    request,
                    authorize=lambda ids=allowed: ids,
                    query_vector_cache=local_cache,
                    skip_rerank=reranker is not None,
                    include_trace=bool(getattr(runtime.settings, "ai_soft_landing_enabled", True)),
                    soft_deadline_ms=doc_soft_ms,
                    dense_backend=prefetched_backend,
                    expand_shorthand=expand_shorthand,
                    subject_hint=subject_hint,
                )
            items = _attach_trace_arms(resp["context"]["items"], resp, retriever=retriever)
            truncated = int((resp.get("trace") or {}).get("query_embeddings_truncated", 0) or 0)
            return [
                record for record in items if record["source_id"] == grant.source_id
            ], local_cache, truncated

        pool = runtime.retrieval_pool
        futures = [
            pool.submit(_retrieve_one, grant, retriever, group_caches[_profile_keys(retriever)[0]])
            for grant, retriever in active
        ]
        for (grant, retriever), future in zip(active, futures):
            if ranked and deadline is not None and (deadline - time.monotonic()) <= 2.5:
                break
            try:
                wait_s = None if deadline is None else max(0.0, deadline - time.monotonic())
                # A timeout here is a TimeoutError, so it falls back like an outage.
                items, local_cache, truncated = future.result(timeout=wait_s)
            except Exception as exc:
                if not (isinstance(exc, ValueError) or _is_retrieval_outage(exc)):
                    raise
                if (
                    isinstance(exc, ValueError)
                    and _is_index_integrity_error(exc)
                    and hasattr(runtime, "mark_index_needs_rebuild")
                ):
                    mark_retriever_error(
                        database,
                        runtime,
                        grant,
                        reason="INDEX_RETRIEVER_ERROR",
                    )
                if _metrics is not None:
                    _metrics["fallback_used"] = True
                continue
            indexed_sources.add(grant.source_id)
            ranked.append(items)
            if _metrics is not None and truncated:
                _metrics["truncated_queries"] = _metrics.get("truncated_queries", 0) + truncated
            cid_key = _profile_keys(retriever)[0]
            g_cache = group_caches[cid_key]
            for key, vec in local_cache.items():
                g_cache.setdefault(key, vec)
        for future in futures:
            future.cancel()  # Frees pool slots still queued after a break or timeout.
    new_vectors: dict = {}
    for cid_key, g_cache in group_caches.items():
        before = group_before[cid_key]
        for key, vec in g_cache.items():
            if key not in before:
                new_vectors[key] = vec
            if query_vector_cache is not None:
                caller_cache.setdefault(key, vec)
    if new_vectors and persist_query_vectors:
        runtime.store_query_vectors(new_vectors)
    if len(indexed_sources) > 1 and bool(getattr(runtime.settings, "ai_global_bm25_enabled", True)):
        global_bm25_records = _attach_global_bm25_hits(active, indexed_sources, question, ranked)
        if global_bm25_records:
            ranked.append(global_bm25_records)
    fallback_sets = []
    for grant in scope.grants:
        if grant.source_id in indexed_sources:
            continue
        if cancelled.is_set():
            raise AppError(409)
        cached = unindexed_canonical.get(grant.source_id)
        if cached is None:
            cached = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
        if cached:
            fallback_sets.append(cached)
    if fallback_sets:
        # One shared ranking for every unindexed document of the class, so a
        # weak window of one document never displaces a strong one of another.
        ranked.append(rank_canonical_scope(fallback_sets, question, per_source=6, limit=10))
        if _metrics is not None and not indexed_sources:
            _metrics["fallback_used"] = True
    if len(ranked) > 1:
        # Per-document retriever scores are not comparable; fuse their ranks
        # with one class-wide lexical ranking while preserving indexed semantic hits.
        candidates = fuse_ranked_lists(
            ranked,
            question,
            per_source=6,
            limit=16 if reranker is not None else 10,
            indexed_sources=indexed_sources,
        )
        if reranker is not None and len(candidates) > 1:
            retrievers = {grant.source_id: retriever for grant, retriever in active}
            reranked, rr_status = _rerank_candidates_with_status(
                reranker,
                question,
                candidates,
                retrievers,
                deadline=deadline,
                cancelled=cancelled,
            )
            if reranked is not None:
                if _metrics is not None:
                    _metrics["rerank_status"] = rr_status
                    _metrics["path"] = "dense_rerank"
                return select_dynamic_topk(reranked, min_k=1, focused_k=3, max_k=4)
            multi_rerank_status = rr_status
        if _metrics is not None:
            _metrics["path"] = "dense_no_rerank" if indexed_sources else "bm25_fallback"
            if multi_rerank_status:
                _metrics["rerank_status"] = multi_rerank_status
        return select_dynamic_topk(candidates, min_k=1, focused_k=3, max_k=4)
    if _metrics is not None:
        if indexed_sources:
            rr = single_rerank_status or multi_rerank_status
            if rr:
                _metrics["rerank_status"] = rr
            _metrics["path"] = "dense_rerank" if rr in ("applied", "applied_partial") else "dense_no_rerank"
        elif fallback_sets:
            _metrics["path"] = "bm25_fallback"
        elif _metrics.get("path") == "unknown":
            _metrics["path"] = "no_sources"
    return select_dynamic_topk(ranked[0], min_k=1, focused_k=3, max_k=4) if ranked else []


def _retrieve(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    context_hint: str = "",
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora: Callable[[], list] | None = None,
    sentence_ids: bool = False,
    subject_hint: str | None = None,
    deadline: float | None = None,
    _metrics: dict | None = None,
) -> list[dict]:
    started = time.perf_counter()
    records = _retrieve_records(
        database,
        runtime,
        question,
        scope,
        cancelled,
        context_hint=context_hint,
        canonical_records=canonical_records,
        corpora=corpora,
        subject_hint=subject_hint,
        deadline=deadline,
        _metrics=_metrics,
    )
    if _metrics is not None:
        _metrics["retrieval_ms"] = _metrics.get("retrieval_ms", 0.0) + (time.perf_counter() - started) * 1000.0
    return _fit_evidence(
        records,
        question=question,
        sentence_ids=sentence_ids,
        runtime_metrics=getattr(runtime, "metrics", None),
    )


def _retrieve_global_summary(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora: Callable[[], list] | None = None,
    sentence_ids: bool = False,
    _metrics: dict | None = None,
) -> tuple[list[dict], dict]:
    started = time.perf_counter()
    active = corpora() if corpora is not None else list(active_corpora(database, runtime, scope))
    sources: list[tuple[str, str, list[dict]]] = []
    indexed_sids: set[str] = set()
    for grant, retriever in active:
        if cancelled.is_set():
            raise AppError(409)
        indexed_sids.add(grant.source_id)
        doc_name = getattr(grant, "title", None) or grant.source_id
        children_map = getattr(retriever, "children", None) or {}
        ordered_ids = getattr(retriever, "row_ids", None) or list(children_map.keys())
        chunks = [
            children_map[cid]
            for cid in ordered_ids
            if cid in children_map
            and children_map[cid].get("source_id") == grant.source_id
            and children_map[cid].get("retrieval_eligible", True)
        ]
        if chunks:
            sources.append((grant.source_id, doc_name, chunks))
    for grant in scope.grants:
        if grant.source_id in indexed_sids:
            continue
        if cancelled.is_set():
            raise AppError(409)
        doc_name = getattr(grant, "title", None) or grant.source_id
        records = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
        if records:
            sources.append((grant.source_id, doc_name, records))
    if not sources:
        return [], {}
    summary = select_global_summary_records(sources, query=question, max_records=10)
    raw_records = list(summary.get("records") or ())
    if not raw_records:
        return [], summary
    fitted = _fit_evidence(
        raw_records,
        question=question,
        sentence_ids=sentence_ids,
        runtime_metrics=getattr(runtime, "metrics", None),
    )
    if _metrics is not None and fitted:
        _metrics["retrieval_ms"] = _metrics.get("retrieval_ms", 0.0) + (
            time.perf_counter() - started
        ) * 1000.0
        _metrics["path"] = "global_summary"
    return fitted, summary


def _doc_candidate_score(records: list[dict], question_terms: set[str]) -> float:
    best = 0.0
    for rec in records[:3]:
        dscore = rec.get("_dense_score")
        if (
            isinstance(dscore, (int, float))
            and not isinstance(dscore, bool)
            and math.isfinite(float(dscore))
        ):
            best = max(best, float(dscore))
        if question_terms:
            rec_terms = query_anchor_terms(str(rec.get("text", "")))
            if rec_terms:
                best = max(best, len(question_terms & rec_terms) / len(question_terms))
    return best


def _retrieve_multidoc_synthesis(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora: Callable[[], list] | None = None,
    subject_hint: str | None = None,
    deadline: float | None = None,
    max_docs: int = 12,
    _metrics: dict | None = None,
) -> tuple[list[dict], dict]:
    started = time.perf_counter()
    unique_grants: list[ActiveGrant] = []
    seen_sids: set[str] = set()
    for grant in scope.grants:
        if grant.source_id not in seen_sids:
            seen_sids.add(grant.source_id)
            unique_grants.append(grant)
    if not unique_grants:
        return [], {}
    total_documents = len(unique_grants)
    doc_names = {
        grant.source_id: (getattr(grant, "title", None) or grant.source_id)
        for grant in unique_grants
    }
    active = corpora() if corpora is not None else list(active_corpora(database, runtime, scope))
    expand_shorthand = bool(getattr(runtime.settings, "ai_shorthand_probe_enabled", True))
    groups: dict[str | None, list[tuple]] = {}
    group_profiles: dict[str | None, list[str]] = {}
    group_caches: dict[str | None, dict] = {}
    for grant, retriever in active:
        cid, pid = _profile_keys(retriever)
        groups.setdefault(cid, []).append((grant, retriever))
        if pid and pid not in group_profiles.setdefault(cid, []):
            group_profiles[cid].append(pid)
        group_caches.setdefault(cid, {})
    for cid, pids in group_profiles.items():
        if pids and active:
            for pid in pids:
                for key, vec in runtime.get_query_vectors(pid, [question]).items():
                    group_caches[cid].setdefault(key, vec)
    prefetched_backend = _prefetch_qdrant_backend(
        database,
        runtime,
        active,
        question=question,
        context_hint="",
        expand_shorthand=expand_shorthand,
        subject_hint=subject_hint,
        groups=groups,
        group_caches=group_caches,
        group_profiles=group_profiles,
    )

    per_doc_entries: list[tuple[float, int, dict]] = []
    q_terms = query_anchor_terms(question)
    indexed_sids: set[str] = set()
    grant_order = {g.source_id: idx for idx, g in enumerate(unique_grants)}
    if active:
        def _collect_one(grant: ActiveGrant, retriever, g_cache: dict) -> list[dict]:
            if cancelled.is_set():
                raise AppError(409)
            local_cache = dict(g_cache)
            request = SearchRequest(
                question,
                context_hint="",
                scope_source_ids=frozenset({grant.source_id}),
            )
            allowed = {
                key
                for key, child in retriever.children.items()
                if child["source_id"] == grant.source_id
            }
            doc_soft_ms: float | None = None
            if deadline is not None:
                configured_soft = getattr(getattr(retriever, "config", None), "soft_deadline_ms", 10000.0)
                rem_ms = (deadline - time.monotonic()) * 1000.0 * 0.35
                doc_soft_ms = max(400.0, min(float(configured_soft), rem_ms))
            resp = _call_retrieve(
                retriever,
                request,
                authorize=lambda ids=allowed: ids,
                query_vector_cache=local_cache,
                skip_rerank=True,
                include_trace=True,
                soft_deadline_ms=doc_soft_ms,
                dense_backend=prefetched_backend,
                expand_shorthand=expand_shorthand,
                subject_hint=subject_hint,
            )
            items = _attach_trace_arms(resp["context"]["items"], resp, retriever=retriever)
            return [r for r in items if r.get("source_id") == grant.source_id][:3]

        futures = [
            runtime.retrieval_pool.submit(
                _collect_one, grant, retriever, group_caches[_profile_keys(retriever)[0]]
            )
            for grant, retriever in active
        ]
        for (grant, _ret), future in zip(active, futures):
            if per_doc_entries and deadline is not None and (deadline - time.monotonic()) <= 3.5:
                break
            try:
                recs = future.result()
            except Exception as exc:
                if not (isinstance(exc, ValueError) or _is_retrieval_outage(exc)):
                    raise
                continue
            indexed_sids.add(grant.source_id)
            if recs:
                per_doc_entries.append(
                    (
                        _doc_candidate_score(recs, q_terms),
                        grant_order.get(grant.source_id, 0),
                        {
                            "source_id": grant.source_id,
                            "document_name": doc_names[grant.source_id],
                            "records": recs,
                        },
                    )
                )

    for grant in unique_grants:
        if grant.source_id in indexed_sids:
            continue
        if cancelled.is_set():
            raise AppError(409)
        records = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
        if not records:
            continue
        ranked_recs = rank_canonical_scope([records], question, per_source=3, limit=3)
        if not ranked_recs:
            ranked_recs = records[:3]
        if ranked_recs:
            per_doc_entries.append(
                (
                    _doc_candidate_score(ranked_recs, q_terms),
                    grant_order.get(grant.source_id, 0),
                    {
                        "source_id": grant.source_id,
                        "document_name": doc_names[grant.source_id],
                        "records": ranked_recs[:3],
                    },
                )
            )

    if not per_doc_entries:
        return [], {}
    per_doc_entries.sort(key=lambda row: (-row[0], row[1]))
    ranked_per_doc = [entry for _, _, entry in per_doc_entries]

    reranker = (
        runtime.try_reranker()
        if hasattr(runtime, "try_reranker")
        else (runtime.reranker() if hasattr(runtime, "reranker") else None)
    )

    def score_sentences(q_text: str, texts: list[str]) -> list[float] | None:
        if reranker is None or not texts:
            return None
        rr_deadline = (
            min(deadline - 3.0, time.monotonic() + 3.5)
            if deadline is not None
            else time.monotonic() + 3.5
        )
        if rr_deadline <= time.monotonic():
            return None
        try:
            scores, deadline_hit = _score_groups_with_status(
                reranker,
                q_text,
                [[txt] for txt in texts],
                deadline=rr_deadline,
                cancelled=cancelled,
            )
        except CircuitOpenError:
            return None
        if deadline_hit or any(sc is None for sc in scores):
            return None
        return [float(sc) for sc in scores if sc is not None]

    selected = select_multidoc_evidence(
        question,
        ranked_per_doc,
        total_documents=total_documents,
        score_sentences_fn=score_sentences if reranker is not None else None,
        max_docs=max_docs,
    )
    raw_records = list(selected.get("records") or ())
    if not raw_records:
        return [], selected.get("coverage") or {}
    fitted = _fit_evidence(
        raw_records,
        question=question,
        sentence_ids=True,
        runtime_metrics=getattr(runtime, "metrics", None),
    )
    if not fitted:
        return [], selected.get("coverage") or {}
    if _metrics is not None:
        _metrics["retrieval_ms"] = _metrics.get("retrieval_ms", 0.0) + (
            time.perf_counter() - started
        ) * 1000.0
        _metrics["path"] = "multidoc_synthesis"
    return fitted, dict(selected.get("coverage") or {})


def _retrieve_multi(
    database: Database,
    runtime: RagRuntime,
    queries: list[str],
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    context_hint: str = "",
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora: Callable[[], list] | None = None,
    sentence_ids: bool = False,
    subject_hint: str | None = None,
    deadline: float | None = None,
    merge_strategy: Literal["rrf", "interleave"] = "rrf",
    persist_query_vectors: bool = True,
    branch_batches_out: list[list[dict]] | None = None,
    _metrics: dict | None = None,
) -> list[dict]:
    started = time.perf_counter()
    batches: list[list[dict]] = []
    vector_cache: dict = {}
    for query in queries:
        if cancelled.is_set():
            raise AppError(409)
        if batches and deadline is not None and (deadline - time.monotonic()) <= 3.0:
            break
        found = _retrieve_records(
            database,
            runtime,
            query,
            scope,
            cancelled,
            context_hint=context_hint,
            query_vector_cache=vector_cache,
            canonical_records=canonical_records,
            corpora=corpora,
            subject_hint=subject_hint,
            deadline=deadline,
            _metrics=_metrics,
            **_optional_kwargs(_retrieve_records, persist_query_vectors=persist_query_vectors),
        )
        if branch_batches_out is not None:
            branch_batches_out.append(list(found) if found else [])
        if found:
            batches.append(found)
    if _metrics is not None:
        _metrics["retrieval_ms"] = _metrics.get("retrieval_ms", 0.0) + (time.perf_counter() - started) * 1000.0
    if not batches:
        return []
    fused = (
        interleave_multi_query_records(batches, per_source=6, limit=10)
        if merge_strategy == "interleave"
        else fuse_multi_query_records(batches, per_source=6, limit=10)
    )
    return _fit_evidence(
        fused,
        question=queries[0],
        sentence_ids=sentence_ids,
        runtime_metrics=getattr(runtime, "metrics", None),
    )


def _doc_hints(
    runtime: RagRuntime,
    scope: GrantSnapshot,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> list[str]:
    hints: list[str] = []
    seen: set[str] = set()
    for grant in scope.grants:
        for record in _canonical_records_for(runtime, grant.document_version_id, canonical_records):
            name = record.get("document_name")
            if isinstance(name, str) and name.strip() and name.strip() != "Tài liệu lớp học":
                clean = name.strip()
                if clean not in seen:
                    seen.add(clean)
                    hints.append(clean)
                break
    return hints


def _evidence_keys(evidence: list[dict]) -> set[tuple[str | None, int | None, str]]:
    return {
        (item["record"].get("source_id"), item["record"].get("page"), item.get("text", ""))
        for item in evidence
    }


def _step_result(
    session: StepSession, event: dict, sources: set[str], citations: list[dict]
) -> TurnResult:
    message = (
        event.get("text")
        or event.get("feedback")
        or {
            "step_correct": "Em đã trả lời đúng bước này.",
            "step_partially_correct": "Câu trả lời của em mới đúng một phần. Em xem lại gợi ý nhé.",
            "step_incorrect": "Câu trả lời chưa đúng. Em thử xem lại gợi ý nhé.",
            "step_invalid_attempt": "Em hãy nhập một câu trả lời hoặc bước tính cụ thể thay vì bỏ qua nhé.",
            "step_revealed": "Xem lại kết quả của bước này rồi thử bước tiếp theo.",
            "check_unavailable": "Chưa thể kiểm tra câu trả lời lúc này.",
        }.get(event["kind"], "Hãy tiếp tục theo gợi ý.")
    )
    hint = event.get("next_hint") or event.get("hint")
    if event["kind"] == "solution":
        steps = event.get("steps") or []
        parts = [
            f"Bước {idx} ({step['goal']}): {step['expected']}" for idx, step in enumerate(steps, 1)
        ]
        if event.get("final_answer"):
            parts.append(f"Kết quả cuối cùng: {event['final_answer']}")
        message = "\n".join(parts) if parts else event.get("final_answer", "")
        citations = [cite for step in steps for cite in step.get("citations", [])]
    elif event["kind"] == "step_revealed":
        message = f"{message}\n\n{event['expected']}"
    if isinstance(hint, dict):
        message = f"{message}\n\n{hint['text']}"
        citations = [*citations, *hint["citations"]]
    summary = event.get("summary")
    if isinstance(summary, dict) and summary.get("final_answer") and event["kind"] != "solution":
        message = f"{message}\n\nKết quả cuối cùng: {summary['final_answer']}"
    rendered = _render(
        {
            "status": "answered",
            "claims": [
                {
                    "text": message,
                    "basis": "source" if citations else "general",
                    "evidence": citations,
                }
            ],
        }
    )
    rendered["step"] = _public_step_view(session)
    rendered["_required_sources"] = sorted(sources)
    if event.get("kind") == "check_unavailable" and isinstance(event.get("error_code"), str):
        rendered["refusal_reason"] = event["error_code"]
    return TurnResult(rendered, event.get("provenance", []), session)


class _JsonClaimStreamExtractor:
    """Incrementally extract clean human-readable `"text"` fields from streaming JSON."""

    def __init__(
        self,
        on_delta: Callable[[str], None],
        is_generating: Callable[[], bool],
    ) -> None:
        self._on_delta = on_delta
        self._is_generating = is_generating
        self._reset()

    def _reset(self) -> None:
        self._raw = ""
        self._scan_pos = 0
        self._in_text = False
        self._escaped = False
        self._unicode_buf: list[str] | None = None
        self._claims: list[str] = []
        self._current: list[str] = []
        self._last_emitted = ""

    def feed(self, token: str | None) -> None:
        if not self._is_generating():
            return
        if token is None:
            self._reset()
            return
        self._raw += token
        while self._scan_pos < len(self._raw):
            if not self._in_text:
                # Look for `"text"` key followed by `:` and opening `"`.
                m = re.search(r'"text"\s*:\s*"', self._raw[self._scan_pos:])
                if m is None:
                    # Keep small tail in case `"text": "` spans chunk boundaries.
                    self._scan_pos = max(self._scan_pos, len(self._raw) - 16)
                    break
                self._scan_pos += m.end()
                self._in_text = True
                self._escaped = False
                self._unicode_buf = None
                self._current = []
                continue

            ch = self._raw[self._scan_pos]
            self._scan_pos += 1
            if self._unicode_buf is not None:
                self._unicode_buf.append(ch)
                if len(self._unicode_buf) == 4:
                    try:
                        self._current.append(chr(int("".join(self._unicode_buf), 16)))
                    except ValueError:
                        pass
                    self._unicode_buf = None
                continue
            if self._escaped:
                self._escaped = False
                if ch == "n":
                    self._current.append("\n")
                elif ch == "t":
                    self._current.append("\t")
                elif ch == "r":
                    pass
                elif ch == "u":
                    self._unicode_buf = []
                else:
                    self._current.append(ch)
                continue
            if ch == "\\":
                self._escaped = True
                continue
            if ch == '"':
                finished = "".join(self._current).strip()
                if finished:
                    self._claims.append(finished)
                self._current = []
                self._in_text = False
                continue
            self._current.append(ch)

        parts = list(self._claims)
        cur = "".join(self._current)
        if cur.strip():
            parts.append(cur)
        rendered = "\n\n".join(parts)
        if rendered and rendered != self._last_emitted:
            self._last_emitted = rendered
            try:
                self._on_delta(rendered)
            except Exception:
                pass


def generate_turn(
    question: str,
    mode: TutorMode,
    session: StepSession | None,
    scope: GrantSnapshot,
    cancelled: Event,
    history: list[dict[str, str]] | None = None,
    *,
    deadline: float | None = None,
    **kwargs,
) -> TurnResult:
    """One tutor turn under one absolute deadline (``AI_TURN_DEADLINE_SECONDS``).

    Every model call made on this thread, judges and retries included, is
    bounded by the same deadline through ``deadline_scope``.
    """
    runtime = kwargs["runtime"]
    seconds = float(getattr(runtime.settings, "ai_turn_deadline_seconds", 25.0))
    if deadline is None:
        deadline = time.monotonic() + seconds
    started = time.perf_counter()
    metrics: dict = {
        "mode": mode.value.lower() if hasattr(mode, "value") else str(mode).lower(),
        "path": "unknown",
        "rerank_status": None,
        "step_event": None,
        "truncated_queries": 0,
        "fallback_used": False,
        "condensed": False,
        "retrieval_ms": 0.0,
        "step_loop_broken": False,
        "off_task_rerouted": False,
        "side_question_kept": False,
    }
    result: TurnResult | None = None
    stage_ref: list[str | None] = [None]
    user_on_status = kwargs.get("on_status")
    user_on_delta = kwargs.pop("on_delta", None)

    def _wrapped_on_status(stage: str) -> None:
        stage_ref[0] = stage
        if user_on_status is not None:
            user_on_status(stage)

    if user_on_delta is not None:
        kwargs["on_status"] = _wrapped_on_status
    extractor = (
        _JsonClaimStreamExtractor(user_on_delta, lambda: stage_ref[0] == "generating")
        if user_on_delta is not None
        else None
    )
    try:
        with deadline_scope(deadline), stream_token_sink(extractor.feed if extractor is not None else None):
            result = _generate_turn(
                question,
                mode,
                session,
                scope,
                cancelled,
                history,
                deadline=deadline,
                _metrics=metrics,
                **kwargs,
            )
        return result
    finally:
        telemetry = getattr(runtime, "tutor_telemetry", None)
        if telemetry is not None:
            turn_ms = (time.perf_counter() - started) * 1000.0
            retrieval_ms = float(metrics.get("retrieval_ms") or 0.0)
            generation_ms = max(0.0, turn_ms - retrieval_ms)
            refusal_reason = result.rendered.get("refusal_reason") if result is not None else None
            logger.info(
                "tutor_turn_trace",
                extra={
                    "path": metrics.get("path"),
                    "fallback_used": bool(metrics.get("fallback_used")),
                    "condensed": bool(metrics.get("condensed")),
                    "anchor_origin": metrics.get("anchor_origin"),
                    "anchor_page": metrics.get("anchor_page"),
                    "structural_ref": metrics.get("structural_ref"),
                    "local_hits": int(metrics.get("local_hits") or 0),
                    "status": result.rendered.get("status") if result is not None else None,
                    "refusal_reason": refusal_reason,
                    "turn_ms": round(turn_ms, 1),
                    "retrieval_ms": round(retrieval_ms, 1),
                },
            )
            prov_flags = {
                f
                for p in (result.provenance if result is not None else ())
                if isinstance(p, dict)
                for f in (p.get("flags") or ())
                if isinstance(f, str)
            }
            rendered_flags = set((result.rendered.get("flags") or ()) if result is not None else ())
            all_flags = prov_flags | rendered_flags
            telemetry.record_turn(
                mode=metrics["mode"],
                path=metrics["path"],
                refusal_reason=refusal_reason,
                rerank_status=metrics.get("rerank_status"),
                step_event=metrics.get("step_event"),
                turn_ms=turn_ms,
                retrieval_ms=retrieval_ms if retrieval_ms > 0.0 else None,
                generation_ms=generation_ms,
                truncated_queries=int(metrics.get("truncated_queries") or 0),
                judge_dropped=1 if "claim_dropped_by_judge" in all_flags else 0,
                judge_deadline="judge_deadline_exceeded" in all_flags or refusal_reason == "judge_deadline_exceeded",
                judge_unavailable="judge_unavailable" in all_flags or refusal_reason == "judge_unavailable",
                lexical_dropped=1 if ("claim_dropped_lexical_gap" in all_flags or "claim_dropped_contradiction" in all_flags) else 0,
                guidance_dropped=1 if "claim_dropped_guidance_only" in all_flags else 0,
                fallback_used=bool(metrics.get("fallback_used")),
                condensed=bool(metrics.get("condensed")),
                step_loop_broken=bool(metrics.get("step_loop_broken")) or ("step_unconfirmed_loop_broken" in all_flags),
                off_task_rerouted=bool(metrics.get("off_task_rerouted")),
                side_question_kept=bool(metrics.get("side_question_kept")),
            )


def _generate_turn(
    question: str,
    mode: TutorMode,
    session: StepSession | None,
    scope: GrantSnapshot,
    cancelled: Event,
    history: list[dict[str, str]] | None = None,
    *,
    runtime: RagRuntime,
    database: Database,
    config: TutorConfig,
    grade: int,
    operation: Operation,
    config_version: int | None = None,
    user_id: str | None = None,
    user_role: str | None = None,
    class_name: str | None = None,
    pinned_problem: dict[str, str] | None = None,
    conversation_memory: dict | None = None,
    history_source_ids: frozenset[str] | None = None,
    history_anchor: ReadingAnchor | None = None,
    viewport_document_id: UUID | None = None,
    viewport_page: int | None = None,
    on_status: Callable[[str], None] | None = None,
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora_list: list | None = None,
    reauthorize: Callable[[], GrantSnapshot] | None = None,
    figure_reader: Callable[[list[dict], str], list[dict]] | None = None,
    deadline: float,
    _metrics: dict | None = None,
) -> TurnResult:
    use_sentence_ids = bool(getattr(runtime.settings, "ai_sentence_id_citations", True))
    step_v2_enabled = bool(getattr(runtime.settings, "ai_step_v2_enabled", True))
    soft_landing_enabled = bool(getattr(runtime.settings, "ai_soft_landing_enabled", True))

    def emit_status(stage: str) -> None:
        if on_status is not None:
            try:
                on_status(stage)
            except Exception as exc:  # noqa: BLE001 - UI status callback must never fail a turn.
                logger.debug("tutor_status_callback_error", extra=error_fields(exc))

    sanitized_ctx_cache: dict | None = None

    def _class_ctx_kwargs(fn: Callable) -> dict:
        nonlocal sanitized_ctx_cache
        if sanitized_ctx_cache is None:
            sanitized_ctx_cache = (
                sanitize_class_context(class_name, _doc_hints(runtime, scope, canonical_records))
                or {}
            )
        clean_class = sanitized_ctx_cache.get("class_name")
        clean_titles = tuple(sanitized_ctx_cache.get("documents", ()))
        params = inspect.signature(fn).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        out: dict = {}
        if accepts_var_kw or "class_name" in params:
            out["class_name"] = clean_class
        if accepts_var_kw or "doc_titles" in params:
            out["doc_titles"] = clean_titles
        return out

    def gate_before_model(sends_evidence: bool) -> None:
        # B6/QAS-04: re-verify access right before source text reaches the model,
        # so a grant revoked after retrieval never lands in a prompt.
        if sends_evidence and reauthorize is not None:
            reauthorize()

    if operation in {"ASK", "CHECK"} and _is_safety_blocked(question):
        if _metrics is not None:
            _metrics["mode"] = "decline"
            _metrics["path"] = "meta_decline"
        return TurnResult(
            _attach_preserved_step(_render(refusal("safety_blocked")), session),
            [],
            step_session=session,
        )

    active_session = (
        session if session is not None and session.state not in ("SOLVED", "REVEALED") else None
    )
    if active_session is not None and not step_session_sources_allowed(
        active_session, scope.source_ids
    ):
        if operation != "ASK":
            raise AppError(403)
        active_session = None
    clarify_from_check = False
    off_task_from_check = False
    if operation == "ASK" and active_session is not None and _is_hint_request_in_step(question):
        operation = "HINT"
    if operation != "ASK":
        if active_session is None:
            raise AppError(409)
        planned_sources = active_session.plan["_ai_sources"]
        cfg_dict = config.to_dict()
        if any(active_session.config.get(k) != cfg_dict.get(k) for k in _STEP_CONFIG_KEYS):
            raise AppError(409)
        if operation == "HINT":
            if active_session.is_v2:
                gate_before_model(bool(planned_sources))
                emit_status("generating")
                try:
                    event = request_hint_v2(
                        runtime.pipeline(),
                        active_session,
                        wait_timeout=_wait_timeout(deadline),
                        cancelled=cancelled,
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
            else:
                event = active_session.next_hint()
            if _metrics is not None:
                _metrics["path"] = "step_fast_path"
                _metrics["step_event"] = event["kind"]
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if operation == "REVEAL":
            if not config.allow_solution_reveal:
                raise AppError(
                    403,
                    code="SOLUTION_REVEAL_DISABLED",
                    message="Giáo viên đã tắt chức năng xem lời giải cho lớp này.",
                )
            try:
                ev_reveal = active_session.reveal_solution()
            except PermissionError as exc:
                if "reveal_requires_attempts" in str(exc):
                    remaining = max(
                        1,
                        int(config.hint_reveal_after) - int(active_session.valid_attempts),
                    )
                    raise AppError(
                        403,
                        code="REVEAL_REQUIRES_ATTEMPTS",
                        message=(
                            f"Em cần tự thử thêm {remaining} lượt có nội dung "
                            "trước khi xem lời giải."
                        ),
                    ) from None
                raise AppError(403) from None
            if _metrics is not None:
                _metrics["path"] = "step_fast_path"
                _metrics["step_event"] = ev_reveal["kind"]
            return _step_result(active_session, ev_reveal, set(planned_sources), [])
        if _is_hint_request_in_step(question):
            if active_session.is_v2:
                gate_before_model(bool(planned_sources))
                emit_status("generating")
                try:
                    event = request_hint_v2(
                        runtime.pipeline(),
                        active_session,
                        wait_timeout=_wait_timeout(deadline),
                        cancelled=cancelled,
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
            else:
                event = active_session.next_hint()
            if _metrics is not None:
                _metrics["path"] = "step_fast_path"
                _metrics["step_event"] = event["kind"]
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if not active_session.is_v2 and _is_clarify_question(question):
            clarify_from_check = True
        else:
            citations = active_session.plan["steps"][active_session.step_index]["evidence"]
            gate_before_model(bool(planned_sources))
            emit_status("generating")
            try:
                if active_session.is_v2:
                    event = check_step_v2(
                        runtime.pipeline(),
                        active_session,
                        question,
                        wait_timeout=_wait_timeout(deadline),
                        cancelled=cancelled,
                    )
                else:
                    event = check_step(
                        runtime.pipeline(),
                        active_session,
                        question,
                        wait_timeout=_wait_timeout(deadline),
                        cancelled=cancelled,
                    )
            except GenerationCancelled:
                raise AppError(409) from None
            except (DeadlineExceeded, SchedulerBusy, GenerationUnavailable) as exc:
                reason = _availability_reason(exc)
                unavailable_ev = {
                    "kind": "check_unavailable",
                    "step": active_session.step_index + 1,
                    "error_code": reason,
                    "feedback": REFUSAL_NOTICE.get(reason, "Chưa thể kiểm tra câu trả lời lúc này."),
                    "provenance": [],
                }
                if _metrics is not None:
                    _metrics["path"] = "step_fast_path"
                    _metrics["step_event"] = "check_unavailable"
                return _step_result(active_session, unavailable_ev, set(planned_sources), [])
            if cancelled.is_set():
                raise AppError(409)
            if event.get("kind") == "side_question":
                if event.get("verdict") == "off_task":
                    off_task_from_check = True
                else:
                    clarify_from_check = True
            else:
                out_citations = (
                    []
                    if (
                        event.get("kind") in ("step_correct", "step_revealed")
                        and isinstance(event.get("next_hint"), dict)
                    )
                    else citations
                )
                if _metrics is not None:
                    _metrics["path"] = "step_fast_path"
                    _metrics["step_event"] = event["kind"]
                    if "step_unconfirmed_loop_broken" in (event.get("flags") or ()):
                        _metrics["step_loop_broken"] = True
                return _step_result(active_session, event, set(planned_sources), out_citations)

    turn_started = time.perf_counter()
    turn_budget_seconds = float(getattr(runtime.settings, "ai_turn_deadline_seconds", 25.0))
    multihop_enabled = bool(getattr(runtime.settings, "ai_multihop_enabled", True))
    pipeline = runtime.pipeline()
    standalone = question
    intent = "DOC_QUESTION"
    needs_retrieval = True
    retrieval_context_hint = ""
    condensed_hint = ""
    extra_provenance: list[dict] = []
    direct = _classify_direct_intent(question) if not clarify_from_check else None
    pinned_text = (
        str(pinned_problem.get("text") or "").strip()
        if isinstance(pinned_problem, dict)
        else ""
    )
    attach_pinned = bool(pinned_text) and (
        _references_pinned_problem(question)
        or (
            has_anaphoric_reference(question)
            and not _is_method_question(question)
            and not _CONCEPTUAL_RE.search(question)
        )
    )
    active_memory = (
        dict(conversation_memory)
        if memory_is_valid(conversation_memory, scope.source_ids)
        else None
    )
    memory_has_source_basis = bool(active_memory and active_memory.get("basis_version_ids"))
    memory_injected_in_condense = False
    memory_summary = str(active_memory["summary"]).strip()[:1400] if active_memory else ""
    memory_concepts = (
        [
            str(c).strip()[:120]
            for c in (active_memory.get("key_concepts") or ())
            if isinstance(c, str) and c.strip()
        ][:8]
        if active_memory
        else []
    )
    memory_open = (
        str(active_memory.get("open_topic") or "").strip()[:200] if active_memory else ""
    )

    def _run_conversation_recap(prov_prefix: list[dict] | None = None) -> TurnResult:
        recap_required_sources: set[str] = set()
        if active_memory:
            for sid in active_memory.get("basis_version_ids") or ():
                if isinstance(sid, str) and sid in scope.source_ids:
                    recap_required_sources.add(sid)
        if history_source_ids:
            for sid in history_source_ids:
                if isinstance(sid, str) and sid in scope.source_ids:
                    recap_required_sources.add(sid)
        gate_before_model(bool(recap_required_sources))
        emit_status("generating")
        recap_doc_names = tuple(
            (
                sanitize_class_context(class_name, _doc_hints(runtime, scope, canonical_records))
                or {}
            ).get("documents", ())
        )
        try:
            recap_out = answer_recap(
                pipeline,
                question,
                memory_summary=memory_summary,
                memory_key_concepts=memory_concepts,
                memory_open_topic=memory_open,
                recent_turns=history or (),
                document_names=recap_doc_names,
                config=config,
                wait_timeout=_wait_timeout(deadline),
                cancelled=cancelled,
                **_optional_kwargs(answer_recap, grade=grade),
            )
        except GenerationCancelled:
            raise AppError(409) from None
        if cancelled.is_set():
            raise AppError(409)
        rendered_recap = dict(recap_out["rendered"])
        if recap_required_sources:
            rendered_recap["_required_sources"] = sorted(recap_required_sources)
        if _metrics is not None:
            _metrics["mode"] = "recap"
            _metrics["path"] = "conversation_recap"
        merged_prov = [*(prov_prefix or ()), *(recap_out.get("provenance") or ())]
        return TurnResult(
            _attach_preserved_step(rendered_recap, active_session),
            merged_prov,
            step_session=active_session,
        )

    def _run_social_ack(prov_prefix: list[dict] | None = None) -> TurnResult:
        if _metrics is not None:
            _metrics["mode"] = "social"
            _metrics["path"] = "social_ack"
        rendered_social = {
            "status": "answered",
            "notice": None,
            "claims": [
                {
                    "text": _social_reply_text(grade),
                    "basis": "general",
                    "citations": [],
                }
            ],
            "missing_parts": [],
        }
        return TurnResult(
            _attach_preserved_step(rendered_social, active_session),
            list(prov_prefix or ()),
            step_session=active_session,
        )

    if operation == "ASK" and not clarify_from_check and _is_conversation_recap_question(question):
        return _run_conversation_recap()
    if (
        operation == "ASK"
        and not clarify_from_check
        and not attach_pinned
        and _is_social_ack(question)
    ):
        return _run_social_ack()

    det_directive = "default" if clarify_from_check else _detect_pedagogical_directive(question)
    condense_history = list((history or [])[-6:])
    if attach_pinned and not any(
        pinned_text[:80] in str(turn.get("content") or "") for turn in condense_history
    ):
        condense_history = [
            {"role": "user", "content": f"[Đề bài đã ghim]: {pinned_text}"},
            *condense_history[-5:],
        ]
    if (
        memory_summary
        and not any("[Ký ức phiên học]" in str(t.get("content") or "") for t in condense_history)
    ):
        mem_turn = {"role": "assistant", "content": f"[Ký ức phiên học]: {memory_summary}"}
        if attach_pinned and condense_history:
            condense_history = [condense_history[0], mem_turn, *condense_history[1:5]]
        else:
            condense_history = [mem_turn, *condense_history[-5:]]
        memory_injected_in_condense = True
    _det_explicit_page = extract_explicit_page(question)
    _det_struct_ref = extract_structural_ref(question)
    _skip_condense_by_anchor = _det_explicit_page is not None or (
        _det_struct_ref is not None
        and (viewport_page is not None or history_anchor is not None)
        and is_underspecified_structural_query(question, _det_struct_ref)
    )
    wants_condense = (
        not _skip_condense_by_anchor
        and bool(condense_history)
        and (
            attach_pinned
            or det_directive != "default"
            or should_condense(question, condense_history)
        )
    )
    det_exercise = _is_concrete_exercise(question) or is_exercise_query(question)
    det_sub_queries = (
        () if (not multihop_enabled or det_exercise) else deterministic_sub_queries(question)
    )
    wants_turn1_router = (
        not condense_history
        and not clarify_from_check
        and not off_task_from_check
        and direct is None
        and not det_exercise
        and _needs_turn1_router(question)
    )
    wants_soft_router = (
        bool(condense_history)
        and not clarify_from_check
        and not off_task_from_check
        and direct is None
        and not det_exercise
        and _needs_soft_session_router(question)
    )
    wants_llm_plan = (
        (
            multihop_enabled
            and (not det_exercise)
            and (not det_sub_queries)
            and (not is_global_summary_query(question))
            and (needs_llm_decompose(question) or needs_query_normalization(question))
        )
        or wants_turn1_router
        or wants_soft_router
    )
    llm_sub_queries: list[str] = []
    llm_needs_bridge = False
    llm_normalized_query = ""
    router_directive = "default"
    condense_cap = 4.0 if (wants_llm_plan and not wants_condense) else 10.0
    if direct is not None and direct[0] in ("META", "OUT_OF_SCOPE") and not attach_pinned:
        intent, needs_retrieval = direct
    elif (
        not clarify_from_check
        and (wants_condense or wants_llm_plan)
        and (tmo := _budget_timeout(deadline, cap=condense_cap)) is not None
    ):
        try:
            if memory_injected_in_condense and memory_has_source_basis:
                gate_before_model(True)
            condensed = condense(
                pipeline,
                question,
                condense_history,
                wait_timeout=tmo,
                cancelled=cancelled,
                force=attach_pinned or det_directive != "default" or wants_llm_plan,
                include_plan=wants_llm_plan,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
            condensed = None
        if cancelled.is_set():
            raise AppError(409)
        if condensed is not None:
            if _metrics is not None:
                _metrics["condensed"] = True
            standalone = condensed["standalone_question"]
            intent = condensed["intent"]
            needs_retrieval = bool(condensed["needs_retrieval"])
            llm_sub_queries = [
                q for q in (condensed.get("sub_queries") or ()) if isinstance(q, str) and q.strip()
            ]
            llm_needs_bridge = bool(condensed.get("needs_bridge", False))
            llm_normalized_query = str(condensed.get("normalized_query") or "").strip()
            raw_dir = condensed.get("directive")
            if isinstance(raw_dir, str) and raw_dir in DIRECTIVES:
                router_directive = raw_dir
            extra_provenance = list(condensed.get("provenance", []))
            if condensed.get("condensed"):
                condensed_hint = standalone
        elif direct is not None:
            intent, needs_retrieval = direct
    elif direct is not None:
        intent, needs_retrieval = direct

    routed = "QUICK_QA" if clarify_from_check else route(mode.value, intent)
    if routed == "DECLINE":
        if _metrics is not None:
            _metrics["mode"] = "decline"
            _metrics["path"] = "meta_decline"
        rendered = _render(refusal("out_of_scope"))
        return TurnResult(
            _attach_preserved_step(rendered, active_session),
            extra_provenance,
            step_session=active_session,
        )
    if routed == "META":
        if _metrics is not None:
            _metrics["mode"] = "meta"
            _metrics["path"] = "meta_decline"
        rendered = {
            "status": "answered",
            "notice": None,
            "claims": [
                {
                    "text": _meta_reply_text(grade),
                    "basis": "general",
                    "citations": [],
                }
            ],
            "missing_parts": [],
        }
        return TurnResult(
            _attach_preserved_step(rendered, active_session),
            extra_provenance,
            step_session=active_session,
        )
    if routed == "SOCIAL":
        return _run_social_ack(extra_provenance)
    if routed == "RECAP":
        return _run_conversation_recap(extra_provenance)

    if off_task_from_check and _metrics is not None:
        _metrics["off_task_rerouted"] = True
    effective_mode = TutorMode.STEP_BY_STEP if routed == "STEP_BY_STEP" else TutorMode.QUICK_QA
    if _metrics is not None:
        _metrics["mode"] = effective_mode.value.lower()
    conceptual_override = _prefers_explanation_over_steps(question) and (
        _is_method_question(question) or not _is_concrete_exercise(standalone)
    )
    if effective_mode == TutorMode.STEP_BY_STEP and (
        (off_task_from_check and intent != "EXERCISE_HELP" and not _is_concrete_exercise(standalone))
        or (intent != "EXERCISE_HELP" and _prefers_explanation_over_steps(standalone))
        or conceptual_override
    ):
        effective_mode = TutorMode.QUICK_QA
        if _metrics is not None:
            _metrics["mode"] = effective_mode.value.lower()
    force_guidance_only = (
        _is_concrete_exercise(standalone)
        or (intent == "EXERCISE_HELP" and not conceptual_override)
        or (router_directive == "guidance_only" and not conceptual_override)
    )
    hint_stage = infer_hint_stage(question, history, force_guidance_only=force_guidance_only)
    if hint_stage in ("tier2", "tier3", "check_attempt"):
        force_guidance_only = True
    if force_guidance_only:
        directive = "guidance_only"
    elif det_directive != "default":
        directive = det_directive
    elif router_directive in DIRECTIVES and router_directive != "guidance_only":
        directive = router_directive
    else:
        directive = "default"
    exercise_locked = (
        effective_mode == TutorMode.STEP_BY_STEP
        or force_guidance_only
        or is_exercise_query(standalone)
    )
    summary_intent = is_global_summary_query(standalone)
    if not multihop_enabled or exercise_locked or summary_intent:
        planned_sub_queries: list[str] = []
    else:
        det_standalone = list(deterministic_sub_queries(standalone))
        planned_sub_queries = (det_standalone or llm_sub_queries)[:3]
    needs_bridge = (
        multihop_enabled
        and effective_mode == TutorMode.QUICK_QA
        and not exercise_locked
        and not summary_intent
        and (needs_bridge_check(standalone) or llm_needs_bridge)
    )
    multidoc_enabled = bool(getattr(runtime.settings, "ai_multidoc_synthesis_enabled", True))
    multidoc_min_docs = int(getattr(runtime.settings, "ai_multidoc_synthesis_min_docs", 6))
    multidoc_max_docs = int(getattr(runtime.settings, "ai_multidoc_synthesis_max_docs", 12))
    unique_grant_count = len({g.document_version_id for g in scope.grants})
    multidoc_intent = (
        multidoc_enabled
        and use_sentence_ids
        and effective_mode == TutorMode.QUICK_QA
        and not exercise_locked
        and is_multidoc_synthesis_query(
            standalone,
            authorized_doc_count=unique_grant_count,
            min_docs=multidoc_min_docs,
        )
    )
    if multidoc_intent:
        planned_sub_queries = []
        needs_bridge = False
    preserved_session = (
        active_session
        if active_session is not None
        and not off_task_from_check
        and (clarify_from_check or _is_clarify_question(question))
        else None
    )
    step_ctx = ""
    if preserved_session is not None:
        if _metrics is not None:
            _metrics["side_question_kept"] = True
        effective_mode = TutorMode.QUICK_QA
        if _metrics is not None:
            _metrics["mode"] = effective_mode.value.lower()
        step_goal = preserved_session.plan["steps"][preserved_session.step_index]["goal"]
        step_ctx = (
            f"Đang hướng dẫn bài: {preserved_session.plan['problem']}. "
            f"Bước {preserved_session.step_index + 1}: {step_goal}"
        )
        retrieval_context_hint = step_ctx
    pinned_hint = f"Đề bài học sinh đã nêu trước đó: {pinned_text[:800]}" if attach_pinned else ""
    memory_hint = (
        f"Ký ức phiên học trước đó: {memory_summary}"
        + (f" (Đang làm dở: {memory_open})" if memory_open else "")
        if memory_summary
        else ""
    )
    gen_hint_parts = [
        part
        for part in (
            condensed_hint,
            step_ctx,
            pinned_hint,
            memory_hint,
            _recent_history_context(history),
        )
        if part
    ]
    generation_context_hint = "\n".join(gen_hint_parts)
    session_to_keep = (
        None
        if (off_task_from_check and mode == TutorMode.QUICK_QA)
        else (preserved_session or active_session)
    )
    should_search = (
        needs_retrieval
        or not config.allow_general_knowledge
        or directive != "default"
        or intent in ("DOC_QUESTION", "EXERCISE_HELP")
    )
    answer_cache = (
        runtime.answer_cache()
        if callable(getattr(runtime, "answer_cache", None))
        else None
    )
    history_needs_condense = bool(history) and should_condense(question, history)
    active_anchor = (
        extract_reading_anchor(
            history,
            scope,
            question=question,
            viewport_document_id=viewport_document_id,
            viewport_page=viewport_page,
        )
        or history_anchor
    )
    structural_ref = extract_structural_ref(question)
    local_deictic = has_local_deictic_ref(question)
    explicit_page = extract_explicit_page(question)
    if active_anchor is not None and active_anchor.origin == "explicit_page":
        if explicit_page is None:
            explicit_page = active_anchor.page
        if structural_ref is None and history and len(question.strip()) <= 24:
            for msg in reversed(history):
                m_role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else None)
                if str(m_role or "").upper() != "USER":
                    continue
                prev_q = getattr(msg, "content", None) or (msg.get("content") if isinstance(msg, dict) else "") or ""
                structural_ref = extract_structural_ref(str(prev_q))
                break
    uses_reading_anchor = active_anchor is not None and (
        explicit_page is not None or structural_ref is not None or local_deictic or bool(condensed_hint)
    )
    if _metrics is not None:
        if active_anchor is not None:
            _metrics["anchor_origin"] = active_anchor.origin
            _metrics["anchor_page"] = active_anchor.page
        if structural_ref is not None:
            _metrics["structural_ref"] = structural_ref.display
    cache_key: str | None = None
    if (
        answer_cache is not None
        and operation == "ASK"
        and effective_mode == TutorMode.QUICK_QA
        and preserved_session is None
        and session_to_keep is None
        and not history_needs_condense
        and not uses_reading_anchor
        and structural_ref is None
        and not attach_pinned
        and active_memory is None
        and should_search
        and not force_guidance_only
        and directive == "default"
    ):
        version_pointer_by_id: dict[UUID, str] = {}
        version_ids = [g.document_version_id for g in scope.grants]
        if version_ids and hasattr(database, "SessionLocal"):
            with database.SessionLocal() as db_session:
                rows = db_session.scalars(
                    select(IndexedDocumentVersion).where(
                        IndexedDocumentVersion.document_version_id.in_(version_ids)
                    )
                ).all()
                for row in rows:
                    version_pointer_by_id[row.document_version_id] = str(
                        row.indexing_run_id or row.corpus_generation_id or ""
                    )
        grant_fps = tuple(
            (
                str(grant.document_version_id),
                grant.access_scope,
                scope.canonical_sha256(grant.document_version_id) or "",
                version_pointer_by_id.get(grant.document_version_id, ""),
            )
            for grant in scope.grants
        )
        cfg_payload = config.to_dict()
        if figure_reader is not None:
            # Answers built with figure readings (C7) must not be served to a turn without
            # them, nor to a turn whose figures another image model would read.
            cfg_payload = {
                **cfg_payload,
                "_figure_reading": FIGURE_READING_PROMPT_VERSION,
                "_figure_reading_model": str(
                    getattr(runtime.settings, "ai_figure_reading_model", None) or ""
                ),
            }
        cfg_digest = sha256(
            json.dumps(cfg_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        cache_key = build_answer_cache_key(
            school_id=str(scope.school_id),
            class_id=str(scope.class_id),
            role=str(user_role or "STUDENT"),
            user_id=user_id,
            share_within_class=bool(
                getattr(runtime.settings, "ai_cache_share_within_class", False)
            ),
            query=standalone,
            grant_fingerprints=grant_fps,
            tutor_config_version=config_version,
            tutor_config_digest=cfg_digest,
            llm_model=str(getattr(runtime.settings, "llm_model", "")),
            sentence_id_citations=use_sentence_ids,
            qa_judge_enabled=bool(getattr(runtime.settings, "ai_qa_judge_enabled", True)),
        )
        try:
            cached_payload = answer_cache.get(cache_key)
        except (OSError, RuntimeError, ValueError, TypeError):
            cached_payload = None
        if isinstance(cached_payload, dict) and isinstance(cached_payload.get("rendered"), dict):
            runtime_metrics = getattr(runtime, "metrics", None)
            if hasattr(runtime_metrics, "record_cache"):
                runtime_metrics.record_cache("hit")
            gate_before_model(True)
            if _metrics is not None:
                _metrics["path"] = "answer_cache"
            return TurnResult(copy.deepcopy(cached_payload["rendered"]), [], step_session=None)
        runtime_metrics = getattr(runtime, "metrics", None)
        if hasattr(runtime_metrics, "record_cache"):
            runtime_metrics.record_cache("miss")

    corpora_cache: list = [list(corpora_list)] if corpora_list is not None else []

    def turn_corpora() -> list:
        # One corpus lookup (DB pointer, compatibility check, retriever load) per turn.
        if not corpora_cache:
            corpora_cache.append(list(active_corpora(database, runtime, scope)))
        return corpora_cache[0]

    def _scope_record_sets() -> list[list[dict]]:
        sets: list[list[dict]] = []
        covered_sids: set[str] = set()
        # Prefer canonical records when available because they carry exact page numbers
        # needed for page-window anchoring and ambiguous structural reference counts.
        for grant in scope.grants:
            recs = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
            if recs:
                covered_sids.add(grant.source_id)
                doc_name = getattr(grant, "document_title", None) or getattr(grant, "title", None) or grant.source_id
                sets.append([{**r, "document_name": r.get("document_name") or doc_name} for r in recs])
        for grant, retriever in turn_corpora():
            if grant.source_id in covered_sids:
                continue
            doc_name = getattr(grant, "document_title", None) or getattr(grant, "title", None) or grant.source_id
            children_map = getattr(retriever, "children", None) or {}
            ordered_ids = getattr(retriever, "row_ids", None) or list(children_map.keys())
            chunks = [
                {**children_map[cid], "document_name": children_map[cid].get("document_name") or doc_name}
                for cid in ordered_ids
                if cid in children_map
                and children_map[cid].get("source_id") == grant.source_id
                and children_map[cid].get("retrieval_eligible", True)
            ]
            if chunks:
                sets.append(chunks)
        return sets

    # Layer 2: Deterministic Ambiguous Structural Reference Clarification Gate.
    # When a student asks about a generic numbered ref ("ví dụ 1", "bài 2") with NO active
    # reading anchor and NO topic/page qualifier, and multiple distinct pages match, ask
    # which chapter/lesson/page they mean instead of falsely returning no_evidence.
    if (
        should_search
        and operation == "ASK"
        and structural_ref is not None
        and (active_anchor is None or active_anchor.origin == "history")
        and is_underspecified_structural_query(question, structural_ref)
        and scope.grants
    ):
        all_sets = _scope_record_sets()
        ambiguous_matches = collect_structural_ref_matches(all_sets, structural_ref)
        if len(ambiguous_matches) >= 2:
            if _metrics is not None:
                _metrics["path"] = "ambiguous_ref_clarification"
            return TurnResult(
                _attach_preserved_step(
                    build_ambiguous_ref_clarification(structural_ref, ambiguous_matches),
                    session_to_keep,
                ),
                extra_provenance,
                step_session=session_to_keep,
            )

    round1_batches: list[list[dict]] = []
    branch_queries: list[str] = []
    multidoc_coverage: dict | None = None
    if should_search:
        emit_status("retrieving")
        evidence = []
        if multidoc_intent:
            evidence, cand_coverage = _retrieve_multidoc_synthesis(
                database,
                runtime,
                standalone,
                scope,
                cancelled,
                canonical_records=canonical_records,
                corpora=turn_corpora,
                subject_hint=class_name,
                deadline=deadline,
                max_docs=multidoc_max_docs,
                _metrics=_metrics,
            )
            if evidence:
                multidoc_coverage = cand_coverage
        if (
            not evidence
            and effective_mode == TutorMode.QUICK_QA
            and not force_guidance_only
            and summary_intent
        ):
            evidence, summary_meta = _retrieve_global_summary(
                database,
                runtime,
                standalone,
                scope,
                cancelled,
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                _metrics=_metrics,
            )
            ambiguous_docs = list(summary_meta.get("ambiguous_chapter_docs") or ())
            if ambiguous_docs and evidence:
                note = (
                    f"Lưu ý: Có {len(ambiguous_docs)} tài liệu cùng có mục được hỏi "
                    f"({', '.join(ambiguous_docs[:4])}); hãy ghi rõ tên từng tài liệu tương ứng."
                )
                generation_context_hint = (
                    f"{generation_context_hint}\n{note}" if generation_context_hint else note
                )
        if not evidence and planned_sub_queries:
            branch_queries = (
                list(planned_sub_queries)
                if len(planned_sub_queries) >= 2
                else [planned_sub_queries[0], standalone]
            )
            evidence = _retrieve_multi(
                database,
                runtime,
                branch_queries,
                scope,
                cancelled,
                context_hint=retrieval_context_hint,
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_kwargs(
                    _retrieve_multi,
                    subject_hint=class_name,
                    merge_strategy="interleave",
                    branch_batches_out=round1_batches,
                ),
            )
        if (
            not evidence
            and not planned_sub_queries
            and llm_normalized_query
            and llm_normalized_query.casefold() != standalone.casefold()
            and not multidoc_intent
            and not summary_intent
        ):
            norm_queries: list[str] = []
            for cand_q in (question.strip(), standalone, llm_normalized_query):
                if cand_q and cand_q.casefold() not in {q.casefold() for q in norm_queries}:
                    norm_queries.append(cand_q)
            evidence = _retrieve_multi(
                database,
                runtime,
                norm_queries[:3],
                scope,
                cancelled,
                context_hint=retrieval_context_hint,
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_kwargs(
                    _retrieve_multi,
                    subject_hint=class_name,
                    merge_strategy="interleave",
                ),
            )
        if not evidence:
            evidence = _retrieve(
                database,
                runtime,
                standalone,
                scope,
                cancelled,
                context_hint=retrieval_context_hint,
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_subject_kwargs(_retrieve, class_name),
            )
        # Layer 1: Active Reading Anchor + Dual-Lane Local Window Retrieval.
        # Prepend chunks around the student's current reading spot ([page-1..page+2])
        # so follow-up / deictic queries ("k hiểu ví dụ 1", "đoạn dưới") stay anchored.
        if uses_reading_anchor and active_anchor is not None:
            anchor_pool: list[dict] = []
            for rset in _scope_record_sets():
                if rset and str(rset[0].get("source_id") or "") == active_anchor.source_id:
                    anchor_pool = rset
                    break
            local_recs = local_anchor_records(
                anchor_pool,
                active_anchor,
                structural_ref=structural_ref,
                page_before=1,
                page_after=2,
                limit=4,
            )
            if not local_recs and active_anchor.origin == "explicit_page" and anchor_pool:
                pool_pages = [p for r in anchor_pool if (p := _record_page(r)) is not None]
                min_p = min(pool_pages) if pool_pages else None
                max_p = max(pool_pages) if pool_pages else None
                if max_p is not None and (active_anchor.page > max_p or (min_p is not None and active_anchor.page < min_p)):
                    if _metrics is not None:
                        _metrics["path"] = "explicit_page_out_of_range"
                    return TurnResult(
                        _attach_preserved_step(
                            build_out_of_range_page_notice(
                                active_anchor.document_name or "Tài liệu lớp",
                                active_anchor.page,
                                min_p,
                                max_p,
                            ),
                            session_to_keep,
                        ),
                        extra_provenance,
                        step_session=session_to_keep,
                    )
            if local_recs:
                local_fitted = _fit_evidence(
                    local_recs,
                    question=question if structural_ref is not None else standalone,
                    sentence_ids=use_sentence_ids,
                    runtime_metrics=getattr(runtime, "metrics", None),
                )
                if local_fitted:
                    merged_ev: list[dict] = []
                    seen_ev: set[tuple[str, str]] = set()
                    for item in (*local_fitted, *evidence):
                        key = (str(item.get("source_id") or ""), str(item.get("text") or "")[:90])
                        if key in seen_ev:
                            continue
                        seen_ev.add(key)
                        merged_ev.append(dict(item))
                        if len(merged_ev) >= 6:
                            break
                    for idx, item in enumerate(merged_ev, start=1):
                        item["id"] = f"S{idx}"
                    evidence = merged_ev
                    if _metrics is not None:
                        _metrics["local_hits"] = len(local_fitted)
                    anchor_label = active_anchor.document_name or "tài liệu lớp"
                    anchor_note = (
                        f"Học sinh đang xem tài liệu '{anchor_label}' quanh trang {active_anchor.page}. "
                        f"Ưu tiên giải thích đúng phần/ví dụ ở vùng trang này."
                    )
                    generation_context_hint = (
                        f"{generation_context_hint}\n{anchor_note}"
                        if generation_context_hint
                        else anchor_note
                    )
                    if structural_ref is not None and (
                        structural_ref.display.casefold() not in standalone.casefold()
                        or active_anchor.origin == "explicit_page"
                        or is_underspecified_structural_query(question, structural_ref)
                        or is_underspecified_structural_query(standalone, structural_ref)
                    ):
                        standalone = (
                            f"Giải thích chi tiết và dễ hiểu {structural_ref.display} "
                            f"trong tài liệu '{anchor_label}' (quanh trang {active_anchor.page})."
                        )
    else:
        evidence = []
    # Tier-2 Knowledge & Strategy Graph (CTGDPT 2018) + SymPy Algebraic Verification.
    # Strictly separated from Tier-1 class document evidence so citations remain pure.
    # Runs for both ASK and side-questions routed out of active STEP_BY_STEP (CHECK).
    kg_sympy_ctx = ""
    if should_search:
        kg_sympy_ctx, kg_telemetry = build_tutor_support_context(
            question,
            subject_hint=class_name,
            grade=grade,
            class_id=str(scope.class_id),
            evidence=evidence,
        )
        if kg_sympy_ctx:
            generation_context_hint = (
                f"{generation_context_hint}\n\n{kg_sympy_ctx}"
                if generation_context_hint
                else kg_sympy_ctx
            )
        if _metrics is not None and kg_telemetry:
            _metrics.update(kg_telemetry)
    rem_for_turn = deadline - time.monotonic()
    harness_budget = min(90.0, rem_for_turn - 45.0)
    if (
        force_guidance_only
        and hint_stage in ("tier1", "check_attempt", "")
        and not cancelled.is_set()
        and harness_budget >= 8.0
    ):
        try:
            emit_status("generating")
            from rag.reasoning import solve_with_reasoning_harness

            harness_res = solve_with_reasoning_harness(
                standalone,
                generator=getattr(pipeline, "generator", None),
                kg_context=kg_sympy_ctx,
                max_attempts=2,
                timeout_s=harness_budget,
                use_thinking=False,
            )
            if harness_res is not None:
                harness_ctx = harness_res.format_internal_context()
                if harness_ctx:
                    generation_context_hint = (
                        f"{generation_context_hint}\n\n{harness_ctx}"
                        if generation_context_hint
                        else harness_ctx
                    )
                import sys as _sys

                print(
                    f"tutor_reasoning_harness | verified={harness_res.verified} "
                    f"| branch={harness_res.winning_branch} | consensus={harness_res.consensus_count} "
                    f"| indep={harness_res.independent_verified} | attempts={harness_res.attempts} "
                    f"| ms={harness_res.elapsed_ms:.0f} | answer={harness_res.answer[:220]}",
                    file=_sys.stderr,
                    flush=True,
                )
        except Exception:  # noqa: BLE001
            pass
    if _metrics is not None and not evidence and _metrics.get("path") == "unknown":
        _metrics["path"] = "no_sources"
    expanded_tried = False
    uncovered_sub_queries = (
        check_branch_coverage(branch_queries, round1_batches)
        if planned_sub_queries and round1_batches
        else []
    )
    if (
        multihop_enabled
        and effective_mode == TutorMode.QUICK_QA
        and not force_guidance_only
        and not summary_intent
        and multidoc_coverage is None
        and should_search
        and evidence
        and scope.grants
        and not cancelled.is_set()
        and (needs_bridge or bool(uncovered_sub_queries))
        and _can_run_evidence_followup(turn_started, deadline, turn_budget_seconds)
        and (tmo := _budget_timeout(deadline, cap=4.0)) is not None
    ):
        gate_before_model(True)
        try:
            followup = evidence_followup(
                pipeline,
                standalone,
                evidence,
                prior_queries=[standalone, *branch_queries],
                missing_aspects=uncovered_sub_queries,
                wait_timeout=tmo,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        except (DeadlineExceeded, GenerationUnavailable, SchedulerBusy, CircuitOpenError):
            followup = {"queries": [], "sufficient": False, "provenance": []}
        if cancelled.is_set():
            raise AppError(409)
        extra_provenance.extend(followup.get("provenance", []))
        if followup["queries"] and not cancelled.is_set():
            expanded_tried = True
            emit_status("retrieving")
            followup_batches: list[list[dict]] = []
            followup_ev = _retrieve_multi(
                database,
                runtime,
                followup["queries"],
                scope,
                cancelled,
                context_hint="",
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_kwargs(
                    _retrieve_multi,
                    subject_hint=class_name,
                    merge_strategy="interleave",
                    persist_query_vectors=False,
                    branch_batches_out=followup_batches,
                ),
            )
            round1_record_lists = [b for b in round1_batches if b] or [
                [item["record"] for item in evidence if isinstance(item.get("record"), dict)]
            ]
            round2_record_lists = [b for b in followup_batches if b] or (
                [[item["record"] for item in followup_ev if isinstance(item.get("record"), dict)]]
                if followup_ev
                else []
            )
            if round2_record_lists:
                merged_records = pack_need_coverage(
                    [*round1_record_lists, *round2_record_lists],
                    per_source=6,
                    max_records=10,
                    max_tokens=2400,
                )
                fitted = _fit_evidence(
                    merged_records,
                    question=standalone,
                    sentence_ids=use_sentence_ids,
                    runtime_metrics=getattr(runtime, "metrics", None),
                )
                if fitted:
                    evidence = fitted
    if (
        not evidence
        and should_search
        and scope.grants
        and not cancelled.is_set()
        and (tmo := _budget_timeout(deadline)) is not None
    ):
        expanded_tried = True
        try:
            expanded = expand_query(
                pipeline,
                standalone,
                doc_hints=_doc_hints(runtime, scope, canonical_records),
                wait_timeout=tmo,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
            expanded = {"queries": [], "provenance": []}
        if cancelled.is_set():
            raise AppError(409)
        extra_provenance.extend(expanded.get("provenance", []))
        if expanded["queries"] and not cancelled.is_set():
            emit_status("retrieving")
            expand_queries = list(expanded["queries"])
            norm_exp = str(expanded.get("normalized_query") or "").strip()
            if norm_exp and norm_exp.casefold() not in {q.casefold() for q in expand_queries}:
                expand_queries.append(norm_exp)
            evidence = _retrieve_multi(
                database,
                runtime,
                expand_queries,
                scope,
                cancelled,
                context_hint="",
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_subject_kwargs(_retrieve_multi, class_name),
            )
    if not evidence and not config.allow_general_knowledge:
        return TurnResult(
            _attach_preserved_step(_render(refusal("no_evidence")), session_to_keep),
            extra_provenance,
            step_session=session_to_keep,
        )
    scope_decision = ScopeDecision(clean_query=standalone)
    scope_gen = getattr(pipeline, "generator", None)
    if (
        operation == "ASK"
        and config.allow_general_knowledge
        and _is_external_inference(pipeline)
        and scope_gen is not None
    ):
        doc_titles = [
            str(getattr(g, "title", "") or getattr(g, "filename", "") or "")
            for g in getattr(scope, "grants", ())
        ]
        scope_decision = route_turn_scope(
            question,
            history,
            doc_titles,
            generator=scope_gen,
        )
        if not scope_decision.use_course_docs:
            # Drop off-topic document chunks and avoid re-priming the model with them.
            evidence = []
            _metrics["scope_gate"] = "general_knowledge"
            generation_context_hint = (
                f"Lưu ý phạm vi: Tài liệu đang mở không phù hợp hoặc học sinh muốn tách khỏi tài liệu. "
                f"Trả lời thẳng từ kiến thức nền chuẩn THPT (tránh nhắc tới: "
                f"{', '.join(scope_decision.excluded_topics) or 'chủ đề lạc đề của tài liệu'})."
            )
        elif evidence:
            filtered_ev = filter_relevant_evidence(
                scope_decision.clean_query or standalone,
                scope_decision.excluded_topics,
                evidence,
                generator=scope_gen,
            )
            if not filtered_ev:
                _metrics["scope_gate"] = "dropped_irrelevant_docs"
                generation_context_hint = (
                    "Lưu ý phạm vi: Các đoạn trích tìm được trong tài liệu đang mở chỉ nhắc thoáng qua "
                    "từ khóa mà không trực tiếp giải thích câu hỏi. Bỏ qua tài liệu và trả lời trực tiếp "
                    "từ kiến thức nền chuẩn THPT."
                )
            evidence = filtered_ev
    if cancelled.is_set():
        raise AppError(409)
    if figure_reader is not None and operation == "ASK" and evidence:
        # Figure crops go to a model too: re-verify the grants before they leave (C7, B6).
        gate_before_model(True)
        evidence = _with_figure_readings(
            evidence,
            figure_reader,
            standalone,
            sentence_ids=use_sentence_ids,
            runtime_metrics=getattr(runtime, "metrics", None),
        )
        if cancelled.is_set():
            raise AppError(409)

    def _finish_quick(
        quick_res: dict,
        quick_ev: list[dict],
        prov: list[dict],
        kept_session: StepSession | None,
        *,
        guidance_only: bool = False,
    ) -> TurnResult:
        final_res = quick_res
        used_soft_landing = False
        flags = set(final_res.get("flags") or ())
        if (
            soft_landing_enabled
            and not guidance_only
            and "claim_dropped_guidance_only" not in flags
            and final_res.get("status") == "insufficient_evidence"
            and not final_res.get("claims")
            and final_res.get("refusal_reason") in (None, "no_evidence", "generation_not_complete", "schema_violation")
        ):
            pointer = _build_soft_landing_pointer(
                standalone,
                quick_ev,
                intent=intent,
                **_optional_kwargs(_build_soft_landing_pointer, grade=grade),
            )
            if pointer is not None:
                final_res = pointer
                used_soft_landing = True
        rendered_out = _render(final_res)
        visual_brief = final_res.get("visual_brief")
        if (
            isinstance(visual_brief, str)
            and visual_brief.strip()
            and not used_soft_landing
            and not cancelled.is_set()
        ):
            try:
                vis_timeout = max(_budget_timeout(deadline, cap=14.0) or 0.0, 14.0)
                widget = generate_visual_widget(
                    question=question,
                    visual_brief=visual_brief,
                    sympy_context=kg_sympy_ctx,
                    generator=getattr(pipeline, "generator", None),
                    guidance_only=guidance_only,
                    timeout=vis_timeout,
                )
                if widget is not None:
                    rendered_out["visual"] = widget.to_dict()
                    # When a bespoke interactive visual widget is generated for the exact problem,
                    # drop loosely attached textbook page figures so an unrelated example never interrupts the answer.
                    rendered_out.pop("media", None)
                    for claim in rendered_out.get("claims") or ():
                        if isinstance(claim, dict):
                            claim.pop("media", None)
                    if _metrics is not None:
                        _metrics["visual_kind"] = widget.kind
            except Exception as exc:  # noqa: BLE001 - visual widget is strictly best-effort.
                logger.warning("tutor_visual_widget_failed", extra=error_fields(exc))
        if used_soft_landing:
            rendered_out["_soft_landing"] = True
        return TurnResult(
            _attach_preserved_step(rendered_out, kept_session),
            prov,
            step_session=kept_session,
        )

    def _run_quick_with_recovery(
        quick_ev: list[dict], *, guidance_only: bool
    ) -> tuple[dict, list[dict]]:
        prov: list[dict] = []
        gate_before_model(bool(quick_ev) or memory_has_source_basis)
        emit_status("generating")
        ctx_kwargs = _class_ctx_kwargs(answer_quick)
        dir_kwargs = _optional_kwargs(answer_quick, directive=directive, hint_stage=hint_stage)
        try:
            q_res = answer_quick(
                pipeline,
                question=standalone,
                evidence=quick_ev,
                config=config,
                grade=grade,
                context_hint=generation_context_hint,
                judge=runtime.settings.ai_qa_judge_enabled,
                use_sentence_ids=use_sentence_ids,
                guidance_only=guidance_only,
                wait_timeout=_wait_timeout(deadline),
                cancelled=cancelled,
                **dir_kwargs,
                **ctx_kwargs,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        except (DeadlineExceeded, SchedulerBusy, GenerationUnavailable, CircuitOpenError) as exc:
            reason = _availability_reason(exc)
            return {**refusal(reason), "flags": [reason], "provenance": []}, []
        if cancelled.is_set():
            raise AppError(409)
        prov.extend(q_res.get("provenance", []))
        refusal_code = q_res.get("refusal_reason")
        if (
            q_res.get("status") == "insufficient_evidence"
            and refusal_code in ("generation_not_complete", "schema_violation")
            and (tmo := _budget_timeout(deadline)) is not None
        ):
            retry_ev = quick_ev[:5] if (refusal_code == "schema_violation" and len(quick_ev) > 5) else quick_ev
            retry_claims = 2 if refusal_code == "generation_not_complete" else None
            if retry_claims is not None or retry_ev is not quick_ev:
                gate_before_model(bool(retry_ev) or memory_has_source_basis)
                emit_status("generating")
                try:
                    retried = answer_quick(
                        pipeline,
                        question=standalone,
                        evidence=retry_ev,
                        config=config,
                        grade=grade,
                        context_hint=generation_context_hint,
                        judge=runtime.settings.ai_qa_judge_enabled,
                        use_sentence_ids=use_sentence_ids,
                        guidance_only=guidance_only,
                        max_claims=retry_claims,
                        wait_timeout=tmo,
                        cancelled=cancelled,
                        **dir_kwargs,
                        **ctx_kwargs,
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
                except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
                    retried = None
                if cancelled.is_set():
                    raise AppError(409)
                if retried is not None:
                    prov.extend(retried.get("provenance", []))
                    if retried.get("status") != "insufficient_evidence":
                        q_res = retried
        return q_res, prov

    if effective_mode == TutorMode.QUICK_QA:
        if multidoc_coverage is not None and evidence:
            gate_before_model(True)
            emit_status("generating")
            ctx_kwargs = _class_ctx_kwargs(synthesize_multidoc)
            try:
                synth_res = synthesize_multidoc(
                    pipeline,
                    question=standalone,
                    evidence=evidence,
                    coverage=multidoc_coverage,
                    config=config,
                    grade=grade,
                    context_hint=generation_context_hint,
                    wait_timeout=_wait_timeout(deadline),
                    cancelled=cancelled,
                    **ctx_kwargs,
                )
            except GenerationCancelled:
                raise AppError(409) from None
            except (DeadlineExceeded, SchedulerBusy, GenerationUnavailable, CircuitOpenError) as exc:
                reason = _availability_reason(exc)
                synth_res = {
                    **refusal(reason),
                    "conflicts": [],
                    "coverage": multidoc_coverage,
                    "flags": [reason],
                    "provenance": [],
                }
            if cancelled.is_set():
                raise AppError(409)
            extra_provenance.extend(synth_res.get("provenance", []))
            refusal_code = synth_res.get("refusal_reason")
            if (
                synth_res.get("status") == "insufficient_evidence"
                and refusal_code in ("generation_not_complete", "schema_violation")
                and (tmo := _budget_timeout(deadline)) is not None
                and (len(evidence) > 8 or refusal_code == "generation_not_complete")
            ):
                retry_ev = evidence[:8] if (refusal_code == "schema_violation" and len(evidence) > 8) else evidence
                retry_claims = 6 if refusal_code == "generation_not_complete" else None
                gate_before_model(bool(retry_ev) or memory_has_source_basis)
                emit_status("generating")
                try:
                    retried = synthesize_multidoc(
                        pipeline,
                        question=standalone,
                        evidence=retry_ev,
                        coverage=multidoc_coverage,
                        config=config,
                        grade=grade,
                        context_hint=generation_context_hint,
                        max_claims=retry_claims,
                        wait_timeout=tmo,
                        cancelled=cancelled,
                        **ctx_kwargs,
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
                except (DeadlineExceeded, SchedulerBusy, GenerationUnavailable, CircuitOpenError):
                    retried = None
                if cancelled.is_set():
                    raise AppError(409)
                if retried is not None:
                    extra_provenance.extend(retried.get("provenance", []))
                    if retried.get("status") != "insufficient_evidence":
                        synth_res = retried
            finished_synth = _finish_quick(
                synth_res, evidence, extra_provenance, session_to_keep, guidance_only=False
            )
            if (
                cache_key is not None
                and answer_cache is not None
                and finished_synth.rendered.get("status") in {"answered", "partially_answered"}
                and not finished_synth.rendered.get("_soft_landing")
            ):
                try:
                    answer_cache.set(
                        cache_key, {"rendered": copy.deepcopy(finished_synth.rendered)}
                    )
                except (OSError, RuntimeError, ValueError, TypeError):
                    pass
            return finished_synth
        result, quick_prov = _run_quick_with_recovery(evidence, guidance_only=force_guidance_only)
        extra_provenance.extend(quick_prov)
        best_ev = evidence
        needs_rescue = "claim_dropped_guidance_only" not in (result.get("flags") or ()) and (
            (
                result.get("status") == "insufficient_evidence"
                and result.get("refusal_reason") in (None, "no_evidence")
            )
            or (result.get("status") == "partially_answered" and bool(result.get("missing_parts")))
        )
        if (
            needs_rescue
            and not expanded_tried
            and should_search
            and scope.grants
            and not cancelled.is_set()
            and (tmo := _budget_timeout(deadline)) is not None
        ):
            expanded_tried = True
            missing_parts = [
                part
                for part in result.get("missing_parts") or []
                if isinstance(part, str) and part.strip()
            ]
            expand_input = (
                f"{standalone} (cần bổ sung: {'; '.join(missing_parts[:2])})"
                if result.get("status") == "partially_answered" and missing_parts
                else standalone
            )
            try:
                expanded = expand_query(
                    pipeline,
                    expand_input,
                    doc_hints=_doc_hints(runtime, scope, canonical_records),
                    wait_timeout=tmo,
                    cancelled=cancelled,
                )
            except GenerationCancelled:
                raise AppError(409) from None
            except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
                expanded = {"queries": [], "provenance": []}
            if cancelled.is_set():
                raise AppError(409)
            extra_provenance.extend(expanded.get("provenance", []))
            if expanded["queries"] and not cancelled.is_set():
                emit_status("retrieving")
                rescued = _retrieve_multi(
                    database,
                    runtime,
                    [standalone, *expanded["queries"]],
                    scope,
                    cancelled,
                    context_hint="",
                    canonical_records=canonical_records,
                    corpora=turn_corpora,
                    sentence_ids=use_sentence_ids,
                    deadline=deadline,
                    _metrics=_metrics,
                    **_optional_kwargs(
                        _retrieve_multi,
                        subject_hint=class_name,
                        merge_strategy="interleave",
                    ),
                )
                if _evidence_keys(rescued) - _evidence_keys(evidence):
                    try:
                        retried, retry_prov = _run_quick_with_recovery(
                            rescued, guidance_only=force_guidance_only
                        )
                    except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
                        retried, retry_prov = None, []
                    extra_provenance.extend(retry_prov)
                    if retried is not None:
                        adopt_retried = (
                            result.get("status") == "insufficient_evidence"
                            and retried.get("status") != "insufficient_evidence"
                        ) or (
                            result.get("status") == "partially_answered"
                            and (
                                retried.get("status") == "answered"
                                or (
                                    retried.get("status") == "partially_answered"
                                    and len(retried.get("claims", [])) > len(result.get("claims", []))
                                )
                            )
                        )
                        if adopt_retried:
                            result = retried
                            best_ev = rescued
        finished_quick = _finish_quick(
            result, best_ev, extra_provenance, session_to_keep, guidance_only=force_guidance_only
        )
        if (
            cache_key is not None
            and answer_cache is not None
            and finished_quick.rendered.get("status") in {"answered", "partially_answered"}
            and not finished_quick.rendered.get("_soft_landing")
        ):
            try:
                answer_cache.set(
                    cache_key, {"rendered": copy.deepcopy(finished_quick.rendered)}
                )
            except (OSError, RuntimeError, ValueError, TypeError):
                pass
        return finished_quick

    problem_text = _truncate_problem(standalone, 600)
    start_fn = start_session_v2 if step_v2_enabled else start_session
    start_kwargs: dict = {
        "problem": problem_text,
        "evidence": evidence,
        "config": config,
        "grade": grade,
        "context_hint": generation_context_hint,
        "wait_timeout": _wait_timeout(deadline),
        "cancelled": cancelled,
    }
    if step_v2_enabled:
        start_kwargs["use_sentence_ids"] = use_sentence_ids
        start_kwargs.update(_class_ctx_kwargs(start_fn))
    gate_before_model(bool(evidence) or memory_has_source_basis)
    emit_status("generating")
    try:
        result = start_fn(pipeline, **start_kwargs)
    except GenerationCancelled:
        raise AppError(409) from None
    except (DeadlineExceeded, SchedulerBusy, GenerationUnavailable, CircuitOpenError) as exc:
        reason = _availability_reason(exc)
        result = {
            "status": "insufficient_evidence",
            "session": None,
            "error_code": reason,
            "provenance": [],
            "flags": [reason],
        }
    if cancelled.is_set():
        raise AppError(409)
    planned = result["session"]
    if (
        planned is None
        and result.get("error_code") not in ("deadline_exceeded", "generator_busy", "generator_unavailable")
        and not expanded_tried
        and should_search
        and scope.grants
        and not cancelled.is_set()
        and (tmo := _budget_timeout(deadline)) is not None
    ):
        expanded_tried = True
        try:
            expanded = expand_query(
                pipeline,
                standalone,
                doc_hints=_doc_hints(runtime, scope, canonical_records),
                wait_timeout=tmo,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
            expanded = {"queries": [], "provenance": []}
        if cancelled.is_set():
            raise AppError(409)
        extra_provenance.extend(expanded.get("provenance", []))
        if expanded["queries"] and not cancelled.is_set():
            emit_status("retrieving")
            rescued = _retrieve_multi(
                database,
                runtime,
                [standalone, *expanded["queries"]],
                scope,
                cancelled,
                context_hint="",
                canonical_records=canonical_records,
                corpora=turn_corpora,
                sentence_ids=use_sentence_ids,
                deadline=deadline,
                _metrics=_metrics,
                **_optional_subject_kwargs(_retrieve_multi, class_name),
            )
            if _evidence_keys(rescued) - _evidence_keys(evidence):
                retry_kwargs = {**start_kwargs, "evidence": rescued, "wait_timeout": _wait_timeout(deadline)}
                gate_before_model(bool(rescued) or memory_has_source_basis)
                emit_status("generating")
                try:
                    retried = start_fn(pipeline, **retry_kwargs)
                except GenerationCancelled:
                    raise AppError(409) from None
                except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
                    retried = None
                if cancelled.is_set():
                    raise AppError(409)
                if retried is not None:
                    if retried["session"] is not None:
                        extra_provenance.extend(result.get("provenance", []))
                        result = retried
                        planned = retried["session"]
                        evidence = rescued
                    else:
                        extra_provenance.extend(retried.get("provenance", []))
    if planned is None:
        extra_provenance.extend(result.get("provenance", []))
        if (
            evidence
            and result.get("error_code") in _STEP_FALLBACK_ERRORS
            and _budget_timeout(deadline) is not None
        ):
            try:
                fb_res, fb_prov = _run_quick_with_recovery(evidence, guidance_only=True)
            except (GenerationUnavailable, SchedulerBusy, CircuitOpenError):
                fb_res, fb_prov = None, []
            extra_provenance.extend(fb_prov)
            if fb_res is not None and fb_res.get("status") != "insufficient_evidence":
                return _finish_quick(
                    fb_res, evidence, extra_provenance, active_session, guidance_only=True
                )
        return TurnResult(
            _attach_preserved_step(
                _render(refusal(result.get("error_code") or "no_evidence")),
                active_session,
            ),
            extra_provenance,
            step_session=active_session,
        )
    sources = {item["record"]["source_id"] for item in evidence}
    planned.plan["_ai_sources"] = sorted(sources)
    hint = {**result["first_hint"], "provenance": [*extra_provenance, *result["provenance"]]}
    if _metrics is not None:
        _metrics["step_event"] = "step_started"
    return _step_result(planned, hint, sources, hint["citations"])
