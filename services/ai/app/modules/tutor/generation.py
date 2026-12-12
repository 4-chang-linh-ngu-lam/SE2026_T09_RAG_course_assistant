import asyncio
import inspect
import math
import re
import time
from collections.abc import Callable
from threading import Event
from typing import Literal
from uuid import UUID

from rag.citations.source_quotes import SourceBoundSchemaError, non_overlapping_sentence_units
from rag.generation.contracts.citations import quote_enums, resolve
from rag.generation.contracts.errors import ContractError, norm_key
from rag.generation.pipeline import GenerationCancelled, GenerationUnavailable
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.deadline import deadline_scope
from rag.generation.runtime.scheduler import SchedulerBusy
from rag.generation.tasks.qa.condense import condense, route, should_condense
from rag.generation.tasks.qa.expand import expand_query
from rag.generation.tasks.qa.quick import answer_quick, refusal
from rag.generation.tasks.qa.render import render_answer
from rag.generation.tasks.qa.step import (
    _META_STEP_RE,
    StepSession,
    check_step,
    check_step_v2,
    request_hint_v2,
    start_session,
    start_session_v2,
)
from rag.search.retrieval_plan import SearchRequest, make_plan
from rag.search.text_reranking import PairBudgetError

from app.common.api import Services
from app.common.db import Database
from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.corpora import active_corpora
from app.modules.tutor.canonical_fallback import (
    fit_quotable_evidence,
    fuse_multi_query_records,
    fuse_ranked_lists,
    rank_canonical_scope,
    resolve_canonical_page,
)
from app.modules.tutor.models import TutorMode
from app.modules.tutor.service import step_session_sources_allowed
from app.modules.tutor.streaming import TurnResult
from app.runtime.rag_runtime import RagRuntime

Operation = Literal["ASK", "CHECK", "HINT", "REVEAL"]
_CONCEPTUAL_RE = re.compile(
    r"\b(hiểu nội dung|nội dung ở trang|nội dung trang|giải thích|khái niệm|định nghĩa|là gì|"
    r"tóm tắt|ý nghĩa|nhược điểm|ưu điểm|tại sao|vì sao|cách giải|phương pháp giải|quy trình giải|"
    r"các bước giải|dạng phương trình|dấu hiệu nhận biết|cách tính|cách tìm|cách xác định|"
    r"(?:tính|tìm|xác định|chọn|lấy)\s+(?:như\s+thế\s+nào|như\s+nào|thế\s+nào|ra\s+sao)|"
    r"làm\s+(?:sao|thế\s+nào|như\s+nào)\s+(?:để\s+)?(?:tính|tìm|xác định))\b",
    re.IGNORECASE,
)
_METHOD_ONLY_RE = re.compile(
    r"\b(cách\s+giải|phương\s+pháp\s+giải|quy\s+trình\s+giải|các\s+bước\s+giải)\b",
    re.IGNORECASE,
)
_EXERCISE_RE = re.compile(
    r"\b(giải\s+(?:(?:giúp|hộ|cho)\s+(?:mình|em|tôi|tớ|bạn)\s+)?(?:bài|phương\s+trình|hệ\s+phương\s+trình|bất\s+phương\s+trình)|"
    r"bài\s+tập|làm\s+bài|tính\s+giá\s+trị|chứng\s+minh|tìm\s+nghiệm|ví\s+dụ\s+\d)\b",
    re.IGNORECASE,
)
_CONCRETE_EXPR_RE = re.compile(
    r"(?:=|y''|y'|f''?\(|\$[^$]+\$|\\(?:frac|int|sqrt|sum)\b|\b\d+[xyztrλ]\b|\b[xyztrλ]\^\d|\b[xyztr]\d*\s*[+\-*/^])",
    re.IGNORECASE,
)
_SOLVE_VERB_RE = re.compile(
    r"\b(giải|tính|tìm|chứng\s+minh|rút\s+gọn|xác\s+định)\b",
    re.IGNORECASE,
)
_TOC_DOTS_RE = re.compile(r"(?:\.\s*){4,}|\bmục\s+lục\b", re.IGNORECASE)
_QUESTION_STOPWORDS = frozenset(
    {
        "là", "gì", "của", "và", "trong", "cho", "với", "như", "nào", "thế", "ra",
        "sao", "tại", "vì", "có", "không", "được", "các", "một", "những", "cách",
        "giải", "tìm", "tính", "làm", "giúp", "mình", "em", "bạn", "tôi", "ạ",
        "nhé", "vậy", "thì", "khi", "nếu", "về", "ở", "đây", "đó", "này", "kia",
        "theo", "trình", "bày", "nêu", "hãy", "hỏi", "biết", "hiểu", "rõ", "thêm",
    }
)
_DISTINCTIVE_TOKEN_RE = re.compile(
    r"(?:y''|y'|c_?\d+|λ|\\[a-z]+|\b\d+(?:[.,]\d+)?\b|[a-zA-Z]\^\d+)",
    re.IGNORECASE,
)
_SOFT_LANDING_TEXT = (
    "Tài liệu lớp chưa đủ căn cứ để trả lời trực tiếp; phần liên quan có thể xem ở trích dẫn dưới đây."
)
_STEP_FALLBACK_ERRORS = frozenset(
    {
        "generation_not_complete",
        "schema_violation",
        "meta_step_rejected",
        "hint_leaks_step_result",
        "step_without_evidence",
        "evidence_not_quotable",
    }
)
_CLARIFY_RE = re.compile(
    r"(\?|\b(tại sao|vì sao|là gì|như thế nào|như nào|thế nào|ra sao|làm sao|"
    r"làm thế nào|làm như nào|sao lại|giải thích|không hiểu|chưa hiểu|khó hiểu|"
    r"ý nghĩa|khái niệm|định nghĩa|ví dụ)\b)",
    re.IGNORECASE,
)
_NEXT_OR_HINT_RE = re.compile(
    r"\b(tiếp theo|bước tiếp|làm tiếp|gợi ý|hướng dẫn tiếp|không biết làm|chưa biết làm|bí rồi)\b",
    re.IGNORECASE,
)
_META_DIRECT_RE = re.compile(
    r"(?:^\s*(?:chào(?:\s+bạn|\s+lumi)?|xin\s+chào|hello|hi)\s*[!?.]*\s*$|"
    r"\b(?:bạn|cậu|mày|lumi|trợ\s+lý)\s+(?:là\s+ai|tên\s+gì|làm\s+được\s+gì|giúp\s+được\s+gì)\b)",
    re.IGNORECASE,
)
_OUT_OF_SCOPE_DIRECT_RE = re.compile(
    r"\b(?:thời\s+tiết|dự\s+báo\s+thời\s+tiết|giá\s+vàng|tỷ\s+giá|chứng\s+khoán|xổ\s+số|kết\s+quả\s+bóng\s+đá)\b",
    re.IGNORECASE,
)
_STEP_CONFIG_KEYS = (
    "allow_general_knowledge",
    "hint_reveal_after",
    "allow_solution_reveal",
    "guidance_level",
)


def _is_method_question(question: str) -> bool:
    return bool(_METHOD_ONLY_RE.search(question)) and "=" not in question


def _is_concrete_exercise(question: str) -> bool:
    if _is_method_question(question):
        return False
    if _EXERCISE_RE.search(question):
        return True
    return bool(_SOLVE_VERB_RE.search(question) and _CONCRETE_EXPR_RE.search(question))


def _prefers_explanation_over_steps(question: str) -> bool:
    if _is_method_question(question):
        return True
    return bool(_CONCEPTUAL_RE.search(question)) and not _is_concrete_exercise(question)


def _is_clarify_question(text: str) -> bool:
    return bool(_CLARIFY_RE.search(text))


def _is_hint_request_in_step(text: str) -> bool:
    stripped = text.strip()
    if not stripped or "=" in stripped or not _NEXT_OR_HINT_RE.search(stripped):
        return False
    words = stripped.split()
    if len(words) > 16:
        return False
    if "?" in stripped or re.search(
        r"\b(như nào|thế nào|ra sao|làm sao|gợi ý|hướng dẫn|không biết|chưa biết|bí rồi)\b",
        stripped,
        re.IGNORECASE,
    ):
        return True
    return len(words) <= 6 and not re.search(r"\d|\bbằng\b", stripped, re.IGNORECASE)


def _classify_direct_intent(question: str) -> tuple[str, bool] | None:
    if _META_DIRECT_RE.search(question):
        return "META", False
    if _OUT_OF_SCOPE_DIRECT_RE.search(question):
        return "OUT_OF_SCOPE", False
    if (
        _is_concrete_exercise(question)
        and not _CONCEPTUAL_RE.search(question)
        and "ví dụ" not in question.casefold()
    ):
        return "EXERCISE_HELP", True
    return None


def _budget_timeout(deadline: float, cap: float = 10.0) -> float | None:
    """Slot wait for an *optional* step, or ``None`` when the turn cannot afford it.

    Callers must check for ``None`` and skip the step; never pass the result
    straight to a model call (``None`` would mean an unbounded slot wait).
    """
    remaining = deadline - time.monotonic()
    if remaining <= 1.5:
        return None
    return max(1.0, min(cap, remaining))


def _wait_timeout(deadline: float, cap: float = 10.0) -> float:
    """Slot wait for a *required* model call; always finite.

    The pipeline also enforces the absolute turn deadline (``deadline_scope``),
    so inference, retries and judges stop when the turn budget is spent.
    """
    return max(0.0, min(cap, deadline - time.monotonic()))


def _attach_trace_arms(items: list[dict], response: dict) -> list[dict]:
    trace = response.get("trace")
    if not isinstance(trace, dict):
        return items
    passes = trace.get("passes") or ()
    if not passes or not isinstance(passes[-1], dict):
        return items
    rows = passes[-1].get("fused") or passes[-1].get("ranked") or ()
    arm_map: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        arms = {
            m.get("arm")
            for m in (row.get("matches") or ())
            if isinstance(m, dict) and isinstance(m.get("arm"), str)
        }
        if arms:
            arm_map[row["id"]] = arms
    if not arm_map:
        return items
    enriched: list[dict] = []
    for rec in items:
        cids = rec.get("child_ids") or (
            [rec["id"]] if isinstance(rec.get("id"), str) else [rec.get("chunk_id")]
        )
        arms: set[str] = set()
        for cid in cids:
            if isinstance(cid, str) and cid in arm_map:
                arms |= arm_map[cid]
        enriched.append({**rec, "_retrieval_arms": sorted(arms)} if arms else rec)
    return enriched


def _content_terms(text: str) -> set[str]:
    tokens = {
        tok
        for tok in norm_key(text).split()
        if len(tok) >= 2 and tok not in _QUESTION_STOPWORDS and not tok.isdigit()
    }
    return tokens


def _distinctive_tokens(text: str) -> set[str]:
    return {m.group(0).casefold() for m in _DISTINCTIVE_TOKEN_RE.finditer(text)}


def _build_soft_landing_pointer(
    question: str, evidence: list[dict], *, intent: str
) -> dict | None:
    """Zero-LLM 5-gate (G1-G5; G4 completed in locate_citations) soft landing pointer."""
    if intent in ("OUT_OF_SCOPE", "META") or not evidence:
        return None
    q_terms = _content_terms(question)
    q_distinct = _distinctive_tokens(question)
    if len(q_terms) < 2 and not q_distinct:
        return None

    selected_cites: list[dict] = []
    used_pages: set[tuple[str | None, int | None]] = set()
    for item in evidence:
        rec = item.get("record") or {}
        arms = set(rec.get("_retrieval_arms") or ())
        # G1: strict consensus between dense and primary lexical arms (not accent_fallback alone).
        if not ({"dense", "lexical"} <= arms):
            continue
        text = item.get("text", "")
        title = item.get("title", "")
        # G3: exclude headings, TOC, or chapter overview stubs.
        if (
            len(text.strip()) < 40
            or _TOC_DOTS_RE.search(text)
            or _TOC_DOTS_RE.search(title)
            or _META_STEP_RE.search(text)
        ):
            continue
        try:
            enums = quote_enums([item])
        except (SourceBoundSchemaError, ContractError, ValueError):
            continue
        allowed = set(enums.get(item["id"], ()))
        if not allowed:
            continue
        best_quote = None
        best_score = 0
        for unit, _, _ in non_overlapping_sentence_units(text):
            if unit not in allowed:
                continue
            u_terms = _content_terms(unit)
            u_distinct = _distinctive_tokens(unit)
            term_hits = len(q_terms & u_terms)
            distinct_hits = len(q_distinct & u_distinct)
            # G2: >= 2 distinct content terms OR >= 1 distinctive math/numeric/LaTeX token.
            if term_hits >= 2 or distinct_hits >= 1:
                score = term_hits + 2 * distinct_hits
                if score > best_score:
                    best_score = score
                    best_quote = unit
        if best_quote is None:
            continue
        try:
            resolved = resolve([{"id": item["id"], "quote": best_quote}], [item], enums)
        except (SourceBoundSchemaError, ContractError, ValueError):
            continue
        if not resolved:
            continue
        cite = resolved[0]
        rec_page = rec.get("page") if type(rec.get("page")) is int else None
        if rec_page is None:
            for sp in cite.get("source_spans") or ():
                if isinstance(sp, dict) and type(sp.get("page")) is int:
                    rec_page = sp["page"]
                    break
        page_key = (cite.get("source_id"), rec_page)
        if rec_page is not None and page_key in used_pages:
            continue
        if rec_page is not None:
            used_pages.add(page_key)
        selected_cites.append(cite)
        if len(selected_cites) >= 2:
            break

    if not selected_cites:
        return None
    return {
        "version": "soft-landing-1",
        "status": "insufficient_evidence",
        "claims": [{"text": _SOFT_LANDING_TEXT, "basis": "source", "evidence": selected_cites}],
        "missing_parts": [],
        "_soft_landing": True,
    }


def _truncate_problem(text: str, limit: int = 600) -> str:
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    cut = clean.rfind(" ", 0, limit)
    return clean[:cut].rstrip() if cut > limit // 2 else clean[:limit]


def _recent_history_context(
    history: list[dict[str, str]] | None, *, max_turns: int = 4, max_chars: int = 240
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


def _attach_preserved_step(rendered: dict, step_session: StepSession | None) -> dict:
    if step_session is None:
        return rendered
    view = step_session.public_view()
    rendered["step"] = {key: view[key] for key in ("state", "step", "total_steps")}
    planned_sources = step_session.plan.get("_ai_sources")
    if isinstance(planned_sources, list) and planned_sources:
        existing = set(rendered.get("_required_sources") or ())
        rendered["_required_sources"] = sorted(existing | set(planned_sources))
    return rendered


def _render(value: dict) -> dict:
    return render_answer(value, lambda _source, _spans: None)


def _call_retrieve(
    retriever,
    request: SearchRequest,
    *,
    authorize,
    query_vector_cache: dict,
    skip_rerank: bool,
    include_trace: bool,
) -> dict:
    params = inspect.signature(retriever.retrieve).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict = {"authorize": authorize}
    optional = {
        "query_vector_cache": query_vector_cache,
        "skip_rerank": skip_rerank,
        "include_trace": include_trace,
    }
    for name, value in optional.items():
        if accepts_var_kw or name in params:
            kwargs[name] = value
    return retriever.retrieve(request, **kwargs)


def _canonical_records_for(
    runtime: RagRuntime,
    version_id: UUID,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> list[dict]:
    if canonical_records is not None and version_id in canonical_records:
        return list(canonical_records[version_id])
    return runtime.canonical_records(version_id)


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
) -> list[dict]:
    ranked = []
    indexed_sources: set[str] = set()
    vector_cache = query_vector_cache if query_vector_cache is not None else {}
    active = corpora() if corpora is not None else list(active_corpora(database, runtime, scope))
    reranker = runtime.reranker() if len(active) > 1 else None
    if active:
        identity = getattr(active[0][1], "identity", None)
        profile = identity.get("profile_id") if isinstance(identity, dict) else None
        if profile:
            hint = context_hint.strip()
            seed_queries = [question, f"{hint}\n{question}"] if hint else [question]
            for key, vec in runtime.get_query_vectors(profile, seed_queries).items():
                vector_cache.setdefault(key, vec)
    before_keys = set(vector_cache)
    if len(active) == 1:
        grant, retriever = active[0]
        if cancelled.is_set():
            raise AppError(409)
        indexed_sources.add(grant.source_id)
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
        resp = _call_retrieve(
            retriever,
            request,
            authorize=lambda ids=allowed: ids,
            query_vector_cache=vector_cache,
            skip_rerank=False,
            include_trace=bool(getattr(runtime.settings, "ai_soft_landing_enabled", True)),
        )
        context = _attach_trace_arms(resp["context"]["items"], resp)
        ranked.append([record for record in context if record["source_id"] == grant.source_id])
    elif active:
        first_ret = active[0][1]
        first_cfg = getattr(first_ret, "config", None)
        if (
            first_cfg is not None
            and "dense" in first_cfg.arms
            and hasattr(first_ret, "_query_vector")
        ):
            plan = make_plan(
                SearchRequest(question, context_hint=context_hint),
                decompose_comparisons=first_cfg.decompose_comparisons,
                accent_fallback=first_cfg.accent_fallback,
            )
            for q_text in plan["queries"]:
                first_ret._query_vector(q_text, vector_cache)

        def _retrieve_one(grant: ActiveGrant, retriever):
            if cancelled.is_set():
                raise AppError(409)
            local_cache = dict(vector_cache)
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
            resp = _call_retrieve(
                retriever,
                request,
                authorize=lambda ids=allowed: ids,
                query_vector_cache=local_cache,
                skip_rerank=reranker is not None,
                include_trace=bool(getattr(runtime.settings, "ai_soft_landing_enabled", True)),
            )
            items = _attach_trace_arms(resp["context"]["items"], resp)
            return [
                record for record in items if record["source_id"] == grant.source_id
            ], local_cache

        pool = runtime.retrieval_pool
        futures = [pool.submit(_retrieve_one, grant, retriever) for grant, retriever in active]
        for (grant, _), future in zip(active, futures):
            items, local_cache = future.result()
            indexed_sources.add(grant.source_id)
            ranked.append(items)
            for key, vec in local_cache.items():
                vector_cache.setdefault(key, vec)
    new_vectors = {k: v for k, v in vector_cache.items() if k not in before_keys}
    if new_vectors:
        runtime.store_query_vectors(new_vectors)
    fallback_sets = []
    for grant in scope.grants:
        if grant.source_id in indexed_sources:
            continue
        if cancelled.is_set():
            raise AppError(409)
        cached = _canonical_records_for(runtime, grant.document_version_id, canonical_records)
        if cached:
            fallback_sets.append(cached)
    if fallback_sets:
        # One shared ranking for every unindexed document of the class, so a
        # weak window of one document never displaces a strong one of another.
        ranked.append(rank_canonical_scope(fallback_sets, question, per_source=6, limit=10))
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
            reranked = _rerank_candidates(reranker, question, candidates, retrievers)
            if reranked is not None:
                return reranked[:10]
        return candidates[:10]
    return ranked[0][:12] if ranked else []


def _rerank_texts(record: dict, retrievers: dict) -> list[str]:
    """Texts to score for one fused record: its children (each fits the pair budget)."""
    retriever = retrievers.get(record.get("source_id"))
    child_ids = record.get("child_ids") or ()
    if retriever is not None and child_ids:
        texts = [
            retriever.children[cid]["search_text"]
            for cid in child_ids
            if cid in retriever.children and retriever.children[cid].get("search_text", "").strip()
        ]
        if texts:
            return texts
    text = record.get("search_text") or record.get("text") or ""
    return [text] if text.strip() else []


def _score_groups(reranker, question: str, groups: list[list[str]]) -> list[float | None]:
    """Max cross-encoder score per group; ``None`` for a group that cannot be scored."""
    flat = [text for group in groups for text in group]
    if not flat:
        return [None] * len(groups)
    try:
        scores, _ = reranker.score(question, flat)
        values = [float(x) for x in scores]
        if len(values) != len(flat):
            raise ValueError("reranker output length")
        out, cursor = [], 0
        for group in groups:
            chunk = values[cursor:cursor + len(group)]
            cursor += len(group)
            out.append(max(chunk) if chunk and all(math.isfinite(v) for v in chunk) else None)
        return out
    except PairBudgetError:
        pass  # One over-budget text must not cancel the reranking of every other candidate.
    out: list[float | None] = []
    for group in groups:
        if not group:
            out.append(None)
            continue
        try:
            scores, _ = reranker.score(question, group)
            values = [float(x) for x in scores]
            out.append(max(values) if values and all(math.isfinite(v) for v in values) else None)
        except (ValueError, RuntimeError):
            out.append(None)
    return out


def _rerank_candidates(reranker, question: str, candidates: list[dict], retrievers: dict):
    """Order fused candidates by cross-encoder score; unscorable ones keep their RRF slot.

    Returns ``None`` (caller keeps RRF order) when the reranker fails at runtime
    or fewer than two candidates could be scored.
    """
    try:
        scores = _score_groups(
            reranker, question, [_rerank_texts(rec, retrievers) for rec in candidates]
        )
    except (ValueError, RuntimeError):
        return None
    scored = [idx for idx, score in enumerate(scores) if score is not None]
    if len(scored) < 2:
        return None
    by_score = iter(sorted(scored, key=lambda idx: (-scores[idx], idx)))
    return [
        candidates[idx] if scores[idx] is None else candidates[next(by_score)]
        for idx in range(len(candidates))
    ]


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
) -> list[dict]:
    return fit_quotable_evidence(
        _retrieve_records(
            database,
            runtime,
            question,
            scope,
            cancelled,
            context_hint=context_hint,
            canonical_records=canonical_records,
            corpora=corpora,
        ),
        question=question,
    )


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
) -> list[dict]:
    batches: list[list[dict]] = []
    vector_cache: dict = {}
    for query in queries:
        if cancelled.is_set():
            raise AppError(409)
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
        )
        if found:
            batches.append(found)
    if not batches:
        return []
    return fit_quotable_evidence(
        fuse_multi_query_records(batches, per_source=6, limit=10),
        question=queries[0],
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
    view = session.public_view()
    rendered["step"] = {key: view[key] for key in ("state", "step", "total_steps")}
    rendered["_required_sources"] = sorted(sources)
    return TurnResult(rendered, event.get("provenance", []), session)


def generate_turn(
    question: str,
    mode: TutorMode,
    session: StepSession | None,
    scope: GrantSnapshot,
    cancelled: Event,
    history: list[dict[str, str]] | None = None,
    **kwargs,
) -> TurnResult:
    """One tutor turn under one absolute deadline (``AI_TURN_DEADLINE_SECONDS``).

    Every model call made on this thread, judges and retries included, is
    bounded by the same deadline through ``deadline_scope``.
    """
    runtime = kwargs["runtime"]
    seconds = float(getattr(runtime.settings, "ai_turn_deadline_seconds", 25.0))
    deadline = time.monotonic() + seconds
    with deadline_scope(deadline):
        return _generate_turn(
            question, mode, session, scope, cancelled, history, deadline=deadline, **kwargs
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
    canonical_records: dict[UUID, list[dict]] | None = None,
    corpora_list: list | None = None,
    reauthorize: Callable[[], GrantSnapshot] | None = None,
    deadline: float,
) -> TurnResult:
    use_sentence_ids = bool(getattr(runtime.settings, "ai_sentence_id_citations", True))
    step_v2_enabled = bool(getattr(runtime.settings, "ai_step_v2_enabled", True))
    soft_landing_enabled = bool(getattr(runtime.settings, "ai_soft_landing_enabled", True))

    def gate_before_model(sends_evidence: bool) -> None:
        # B6/QAS-04: re-verify access right before source text reaches the model,
        # so a grant revoked after retrieval never lands in a prompt.
        if sends_evidence and reauthorize is not None:
            reauthorize()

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
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if operation == "REVEAL":
            if not config.allow_solution_reveal:
                raise AppError(403)
            return _step_result(
                active_session, active_session.reveal_solution(), set(planned_sources), []
            )
        if _is_hint_request_in_step(question):
            if active_session.is_v2:
                gate_before_model(bool(planned_sources))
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
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if not active_session.is_v2 and _is_clarify_question(question):
            clarify_from_check = True
        else:
            citations = active_session.plan["steps"][active_session.step_index]["evidence"]
            gate_before_model(bool(planned_sources))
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
            if cancelled.is_set():
                raise AppError(409)
            if event.get("kind") == "side_question":
                clarify_from_check = True
            else:
                return _step_result(active_session, event, set(planned_sources), citations)

    pipeline = runtime.pipeline()
    standalone = question
    intent = "DOC_QUESTION"
    needs_retrieval = True
    context_hint = ""
    extra_provenance: list[dict] = []
    direct = _classify_direct_intent(question) if not clarify_from_check else None
    if direct is not None and direct[0] in ("META", "OUT_OF_SCOPE"):
        intent, needs_retrieval = direct
    elif (
        not clarify_from_check
        and history
        and should_condense(question, history)
        and (tmo := _budget_timeout(deadline)) is not None
    ):
        try:
            condensed = condense(pipeline, question, history, wait_timeout=tmo, cancelled=cancelled)
        except GenerationCancelled:
            raise AppError(409) from None
        except (GenerationUnavailable, SchedulerBusy):
            condensed = None
        if cancelled.is_set():
            raise AppError(409)
        if condensed is not None:
            standalone = condensed["standalone_question"]
            intent = condensed["intent"]
            needs_retrieval = bool(condensed["needs_retrieval"])
            extra_provenance = list(condensed.get("provenance", []))
            if condensed.get("condensed"):
                context_hint = standalone
        elif direct is not None:
            intent, needs_retrieval = direct
    elif direct is not None:
        intent, needs_retrieval = direct

    routed = "QUICK_QA" if clarify_from_check else route(mode.value, intent)
    if routed == "DECLINE":
        rendered = _render(refusal("out_of_scope"))
        return TurnResult(
            _attach_preserved_step(rendered, active_session),
            extra_provenance,
            step_session=active_session,
        )
    if routed == "META":
        rendered = {
            "status": "answered",
            "notice": None,
            "claims": [
                {
                    "text": "Mình là Trợ lý học tập Lumi. Bạn có thể đặt câu hỏi về tài liệu của lớp hoặc chọn chế độ hướng dẫn từng bước để luyện giải bài tập.",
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

    effective_mode = TutorMode.STEP_BY_STEP if routed == "STEP_BY_STEP" else TutorMode.QUICK_QA
    if effective_mode == TutorMode.STEP_BY_STEP and (
        (intent != "EXERCISE_HELP" and _prefers_explanation_over_steps(standalone))
        or (
            _prefers_explanation_over_steps(question)
            and (_is_method_question(question) or not _is_concrete_exercise(standalone))
        )
    ):
        effective_mode = TutorMode.QUICK_QA
    force_guidance_only = _is_concrete_exercise(standalone) and not config.allow_solution_reveal
    preserved_session = (
        active_session
        if active_session is not None and (clarify_from_check or _is_clarify_question(question))
        else None
    )
    if preserved_session is not None:
        effective_mode = TutorMode.QUICK_QA
        step_goal = preserved_session.plan["steps"][preserved_session.step_index]["goal"]
        step_ctx = (
            f"Đang hướng dẫn bài: {preserved_session.plan['problem']}. "
            f"Bước {preserved_session.step_index + 1}: {step_goal}"
        )
        context_hint = f"{context_hint}\n{step_ctx}".strip() if context_hint else step_ctx
    history_ctx = _recent_history_context(history)
    generation_context_hint = (
        f"{context_hint}\n{history_ctx}".strip()
        if context_hint and history_ctx
        else (context_hint or history_ctx)
    )
    session_to_keep = preserved_session or active_session
    should_search = needs_retrieval or not config.allow_general_knowledge
    corpora_cache: list = [list(corpora_list)] if corpora_list is not None else []

    def turn_corpora() -> list:
        # One corpus lookup (DB pointer, compatibility check, retriever load) per turn.
        if not corpora_cache:
            corpora_cache.append(list(active_corpora(database, runtime, scope)))
        return corpora_cache[0]
    evidence = (
        _retrieve(
            database,
            runtime,
            standalone,
            scope,
            cancelled,
            context_hint=context_hint,
            canonical_records=canonical_records,
            corpora=turn_corpora,
        )
        if should_search
        else []
    )
    expanded_tried = False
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
        except (GenerationUnavailable, SchedulerBusy):
            expanded = {"queries": [], "provenance": []}
        if cancelled.is_set():
            raise AppError(409)
        extra_provenance.extend(expanded.get("provenance", []))
        if expanded["queries"] and not cancelled.is_set():
            evidence = _retrieve_multi(
                database,
                runtime,
                expanded["queries"],
                scope,
                cancelled,
                context_hint=context_hint,
                canonical_records=canonical_records,
                corpora=turn_corpora,
            )
    if not evidence and not config.allow_general_knowledge:
        return TurnResult(
            _attach_preserved_step(_render(refusal("no_evidence")), session_to_keep),
            extra_provenance,
            step_session=session_to_keep,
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
            pointer = _build_soft_landing_pointer(standalone, quick_ev, intent=intent)
            if pointer is not None:
                final_res = pointer
                used_soft_landing = True
        rendered_out = _render(final_res)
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
        gate_before_model(bool(quick_ev))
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
            )
        except GenerationCancelled:
            raise AppError(409) from None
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
                gate_before_model(bool(retry_ev))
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
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
                except (GenerationUnavailable, SchedulerBusy):
                    retried = None
                if cancelled.is_set():
                    raise AppError(409)
                if retried is not None:
                    prov.extend(retried.get("provenance", []))
                    if retried.get("status") != "insufficient_evidence":
                        q_res = retried
        return q_res, prov

    if effective_mode == TutorMode.QUICK_QA:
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
            except (GenerationUnavailable, SchedulerBusy):
                expanded = {"queries": [], "provenance": []}
            if cancelled.is_set():
                raise AppError(409)
            extra_provenance.extend(expanded.get("provenance", []))
            if expanded["queries"] and not cancelled.is_set():
                rescued = _retrieve_multi(
                    database,
                    runtime,
                    [standalone, *expanded["queries"]],
                    scope,
                    cancelled,
                    context_hint=context_hint,
                    canonical_records=canonical_records,
                    corpora=turn_corpora,
                )
                if _evidence_keys(rescued) - _evidence_keys(evidence):
                    try:
                        retried, retry_prov = _run_quick_with_recovery(
                            rescued, guidance_only=force_guidance_only
                        )
                    except (GenerationUnavailable, SchedulerBusy):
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
        return _finish_quick(
            result, best_ev, extra_provenance, session_to_keep, guidance_only=force_guidance_only
        )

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
    gate_before_model(bool(evidence))
    try:
        result = start_fn(pipeline, **start_kwargs)
    except GenerationCancelled:
        raise AppError(409) from None
    if cancelled.is_set():
        raise AppError(409)
    planned = result["session"]
    if (
        planned is None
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
        except (GenerationUnavailable, SchedulerBusy):
            expanded = {"queries": [], "provenance": []}
        if cancelled.is_set():
            raise AppError(409)
        extra_provenance.extend(expanded.get("provenance", []))
        if expanded["queries"] and not cancelled.is_set():
            rescued = _retrieve_multi(
                database,
                runtime,
                [standalone, *expanded["queries"]],
                scope,
                cancelled,
                context_hint=context_hint,
                canonical_records=canonical_records,
                corpora=turn_corpora,
            )
            if _evidence_keys(rescued) - _evidence_keys(evidence):
                retry_kwargs = {**start_kwargs, "evidence": rescued, "wait_timeout": _wait_timeout(deadline)}
                gate_before_model(bool(rescued))
                try:
                    retried = start_fn(pipeline, **retry_kwargs)
                except GenerationCancelled:
                    raise AppError(409) from None
                except (GenerationUnavailable, SchedulerBusy):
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
            except (GenerationUnavailable, SchedulerBusy):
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
    return _step_result(planned, hint, sources, hint["citations"])


async def locate_citations(
    services: Services,
    result: TurnResult,
    snapshot: GrantSnapshot,
    *,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> None:
    grants = {grant.source_id: grant for grant in snapshot.grants}
    unique_requests: dict[tuple, tuple[ActiveGrant, tuple]] = {}
    cite_keys: list[tuple[dict, tuple]] = []
    for claim in result.rendered["claims"]:
        for cite in claim["citations"]:
            source_id = cite["source_id"]
            grant = grants.get(source_id)
            if grant is None:
                raise AppError(403)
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
            if exc.status_code != 503:
                raise
            return key, None

    locations = dict(
        await asyncio.gather(
            *(_fetch(key, grant, spans) for key, (grant, spans) in unique_requests.items())
        )
    )
    locate_verified_cites: set[tuple] = set()
    for cite, key in cite_keys:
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
        if location is not None:
            locate_verified_cites.add((id(cite), key))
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
                resolved_page = resolve_canonical_page(
                    _canonical_records_for(
                        services.runtime, grant.document_version_id, canonical_records
                    ),
                    cite.get("quote"),
                    cite.get("source_spans", ()),
                )
                if resolved_page is not None:
                    loc_dict["page"] = resolved_page
            cite["location"] = loc_dict
        else:
            page = resolve_canonical_page(
                _canonical_records_for(
                    services.runtime, grant.document_version_id, canonical_records
                ),
                cite.get("quote"),
                cite.get("source_spans", ()),
            )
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
            fallback = _render(refusal("no_evidence"))
            if preserved_step is not None:
                fallback["step"] = preserved_step
            if req_sources is not None:
                fallback["_required_sources"] = req_sources
            result.rendered = fallback
