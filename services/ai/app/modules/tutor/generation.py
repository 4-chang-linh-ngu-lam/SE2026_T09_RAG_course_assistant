import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
import math
import re
from threading import Event
from typing import Literal

from rag.generation.pipeline import GenerationCancelled
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.condense import condense, route, should_condense
from rag.generation.tasks.qa.expand import expand_query
from rag.generation.tasks.qa.quick import answer_quick, refusal
from rag.generation.tasks.qa.render import render_answer
from rag.generation.tasks.qa.step import StepSession, check_step, start_session
from rag.search.retrieval_plan import SearchRequest, make_plan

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
from app.modules.tutor.streaming import TurnResult
from app.runtime.rag_runtime import RagRuntime

Operation = Literal["ASK", "CHECK", "HINT", "REVEAL"]
_CONCEPTUAL_RE = re.compile(
    r"\b(hiểu nội dung|nội dung ở trang|nội dung trang|giải thích|khái niệm|định nghĩa|là gì|tóm tắt|ý nghĩa|nhược điểm|ưu điểm)\b",
    re.IGNORECASE,
)
_EXERCISE_RE = re.compile(
    r"\b(giải bài|bài tập|làm bài|tính giá trị|chứng minh|tìm nghiệm|giải phương trình|ví dụ\s+\d)\b",
    re.IGNORECASE,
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


def _prefers_explanation_over_steps(question: str) -> bool:
    return bool(_CONCEPTUAL_RE.search(question)) and not bool(_EXERCISE_RE.search(question))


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
        _EXERCISE_RE.search(question)
        and not _CONCEPTUAL_RE.search(question)
        and "ví dụ" not in question.casefold()
    ):
        return "EXERCISE_HELP", True
    return None


def _truncate_problem(text: str, limit: int = 600) -> str:
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    cut = clean.rfind(" ", 0, limit)
    return clean[:cut].rstrip() if cut > limit // 2 else clean[:limit]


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


def _retrieve_records(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    context_hint: str = "",
    query_vector_cache: dict | None = None,
) -> list[dict]:
    ranked = []
    indexed_sources: set[str] = set()
    vector_cache = query_vector_cache if query_vector_cache is not None else {}
    active = list(active_corpora(database, runtime, scope))
    reranker = runtime.reranker() if len(active) > 1 else None
    if active:
        profile = active[0][1].identity["profile_id"]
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
        context = retriever.retrieve(
            request,
            authorize=lambda ids=allowed: ids,
            query_vector_cache=vector_cache,
            skip_rerank=False,
            include_trace=False,
        )["context"]["items"]
        ranked.append([record for record in context if record["source_id"] == grant.source_id])
    elif active:
        first_ret = active[0][1]
        if "dense" in first_ret.config.arms:
            plan = make_plan(
                SearchRequest(question, context_hint=context_hint),
                decompose_comparisons=first_ret.config.decompose_comparisons,
                accent_fallback=first_ret.config.accent_fallback,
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
            items = retriever.retrieve(
                request,
                authorize=lambda ids=allowed: ids,
                query_vector_cache=local_cache,
                skip_rerank=reranker is not None,
                include_trace=False,
            )["context"]["items"]
            return [record for record in items if record["source_id"] == grant.source_id], local_cache

        with ThreadPoolExecutor(max_workers=min(len(active), 4), thread_name_prefix="ai-ret") as pool:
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
        cached = runtime.canonical_records(grant.document_version_id)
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
            try:
                scores, _ = reranker.score(
                    question,
                    [rec.get("search_text") or rec.get("text") or "" for rec in candidates],
                )
                if len(scores) == len(candidates) and all(
                    math.isfinite(float(score)) for score in scores
                ):
                    ordered = sorted(
                        range(len(candidates)),
                        key=lambda idx: (-float(scores[idx]), idx),
                    )
                    return [candidates[idx] for idx in ordered[:10]]
            except (ValueError, RuntimeError):
                pass
        return candidates[:10]
    return ranked[0][:12] if ranked else []


def _retrieve(
    database: Database,
    runtime: RagRuntime,
    question: str,
    scope: GrantSnapshot,
    cancelled: Event,
    *,
    context_hint: str = "",
) -> list[dict]:
    return fit_quotable_evidence(
        _retrieve_records(database, runtime, question, scope, cancelled, context_hint=context_hint),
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
        )
        if found:
            batches.append(found)
    if not batches:
        return []
    return fit_quotable_evidence(
        fuse_multi_query_records(batches, per_source=6, limit=10),
        question=queries[0],
    )


def _doc_hints(runtime: RagRuntime, scope: GrantSnapshot) -> list[str]:
    hints: list[str] = []
    seen: set[str] = set()
    for grant in scope.grants:
        for record in runtime.canonical_records(grant.document_version_id):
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
            f"Bước {idx} ({step['goal']}): {step['expected']}"
            for idx, step in enumerate(steps, 1)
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
    *,
    runtime: RagRuntime,
    database: Database,
    config: TutorConfig,
    grade: int,
    operation: Operation,
) -> TurnResult:
    active_session = (
        session if session is not None and session.state not in ("SOLVED", "REVEALED") else None
    )
    clarify_from_check = False
    if operation != "ASK":
        if active_session is None:
            raise AppError(409)
        planned_sources = active_session.plan.get("_ai_sources")
        if planned_sources is None or not set(planned_sources) <= scope.source_ids:
            raise AppError(403)
        cfg_dict = config.to_dict()
        if any(active_session.config.get(k) != cfg_dict.get(k) for k in _STEP_CONFIG_KEYS):
            raise AppError(409)
        if operation == "HINT":
            event = active_session.next_hint()
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if operation == "REVEAL":
            if not config.allow_solution_reveal:
                raise AppError(403)
            return _step_result(
                active_session, active_session.reveal_solution(), set(planned_sources), []
            )
        if _is_hint_request_in_step(question):
            event = active_session.next_hint()
            return _step_result(active_session, event, set(planned_sources), event["citations"])
        if _is_clarify_question(question):
            clarify_from_check = True
        else:
            citations = active_session.plan["steps"][active_session.step_index]["evidence"]
            try:
                event = check_step(
                    runtime.pipeline(),
                    active_session,
                    question,
                    wait_timeout=10,
                    cancelled=cancelled,
                )
            except GenerationCancelled:
                raise AppError(409) from None
            if cancelled.is_set():
                raise AppError(409)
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
    elif not clarify_from_check and history and should_condense(question, history):
        try:
            condensed = condense(
                pipeline, question, history, wait_timeout=10, cancelled=cancelled
            )
        except GenerationCancelled:
            raise AppError(409) from None
        if cancelled.is_set():
            raise AppError(409)
        standalone = condensed["standalone_question"]
        intent = condensed["intent"]
        needs_retrieval = bool(condensed["needs_retrieval"])
        extra_provenance = list(condensed.get("provenance", []))
        if condensed.get("condensed"):
            context_hint = standalone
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
    if (
        effective_mode == TutorMode.STEP_BY_STEP
        and intent != "EXERCISE_HELP"
        and _prefers_explanation_over_steps(standalone)
    ):
        effective_mode = TutorMode.QUICK_QA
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
    session_to_keep = preserved_session or active_session
    should_search = needs_retrieval or not config.allow_general_knowledge
    evidence = (
        _retrieve(database, runtime, standalone, scope, cancelled, context_hint=context_hint)
        if should_search
        else []
    )
    expanded_tried = False
    if not evidence and should_search and scope.grants and not cancelled.is_set():
        expanded_tried = True
        try:
            expanded = expand_query(
                pipeline,
                standalone,
                doc_hints=_doc_hints(runtime, scope),
                wait_timeout=10,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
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
            )
    if not evidence and not config.allow_general_knowledge:
        return TurnResult(
            _attach_preserved_step(_render(refusal("no_evidence")), session_to_keep),
            extra_provenance,
            step_session=session_to_keep,
        )
    if cancelled.is_set():
        raise AppError(409)
    if effective_mode == TutorMode.QUICK_QA:
        try:
            result = answer_quick(
                pipeline,
                question=standalone,
                evidence=evidence,
                config=config,
                grade=grade,
                context_hint=context_hint,
                judge=runtime.settings.ai_qa_judge_enabled,
                wait_timeout=10,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
        if cancelled.is_set():
            raise AppError(409)
        needs_rescue = (
            result.get("status") == "insufficient_evidence"
            and result.get("refusal_reason") in (None, "no_evidence")
        ) or (
            result.get("status") == "partially_answered"
            and bool(result.get("missing_parts"))
        )
        if (
            needs_rescue
            and not expanded_tried
            and should_search
            and scope.grants
            and not cancelled.is_set()
        ):
            expanded_tried = True
            missing_parts = [
                part for part in result.get("missing_parts") or [] if isinstance(part, str) and part.strip()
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
                    doc_hints=_doc_hints(runtime, scope),
                    wait_timeout=10,
                    cancelled=cancelled,
                )
            except GenerationCancelled:
                raise AppError(409) from None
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
                )
                if _evidence_keys(rescued) - _evidence_keys(evidence):
                    try:
                        retried = answer_quick(
                            pipeline,
                            question=standalone,
                            evidence=rescued,
                            config=config,
                            grade=grade,
                            context_hint=context_hint,
                            judge=runtime.settings.ai_qa_judge_enabled,
                            wait_timeout=10,
                            cancelled=cancelled,
                        )
                    except GenerationCancelled:
                        raise AppError(409) from None
                    if cancelled.is_set():
                        raise AppError(409)
                    extra_provenance.extend(result["provenance"])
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
                    else:
                        extra_provenance.extend(retried["provenance"])
        return TurnResult(
            _attach_preserved_step(_render(result), session_to_keep),
            [*extra_provenance, *result["provenance"]],
            step_session=session_to_keep,
        )
    problem_text = _truncate_problem(standalone, 600)
    try:
        result = start_session(
            pipeline,
            problem=problem_text,
            evidence=evidence,
            config=config,
            grade=grade,
            wait_timeout=10,
            cancelled=cancelled,
        )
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
    ):
        expanded_tried = True
        try:
            expanded = expand_query(
                pipeline,
                standalone,
                doc_hints=_doc_hints(runtime, scope),
                wait_timeout=10,
                cancelled=cancelled,
            )
        except GenerationCancelled:
            raise AppError(409) from None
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
            )
            if _evidence_keys(rescued) - _evidence_keys(evidence):
                try:
                    retried = start_session(
                        pipeline,
                        problem=problem_text,
                        evidence=rescued,
                        config=config,
                        grade=grade,
                        wait_timeout=10,
                        cancelled=cancelled,
                    )
                except GenerationCancelled:
                    raise AppError(409) from None
                if cancelled.is_set():
                    raise AppError(409)
                extra_provenance.extend(result["provenance"])
                if retried["session"] is not None:
                    result = retried
                    planned = retried["session"]
                    evidence = rescued
                else:
                    extra_provenance.extend(retried["provenance"])
    if planned is None:
        return TurnResult(
            _attach_preserved_step(
                _render(refusal(result.get("error_code") or "no_evidence")),
                active_session,
            ),
            [*extra_provenance, *result["provenance"]],
            step_session=active_session,
        )
    sources = {item["record"]["source_id"] for item in evidence}
    planned.plan["_ai_sources"] = sorted(sources)
    hint = {**result["first_hint"], "provenance": [*extra_provenance, *result["provenance"]]}
    return _step_result(planned, hint, sources, hint["citations"])


async def locate_citations(services: Services, result: TurnResult, snapshot: GrantSnapshot) -> None:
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
    for cite, key in cite_keys:
        grant, _ = unique_requests[key]
        location = locations[key]
        cite["document_id"] = str(grant.document_id)
        explicit_page = next(
            (
                span["page"]
                for span in cite.get("source_spans", ())
                if isinstance(span, dict)
                and type(span.get("page")) is int
                and span["page"] >= 1
            ),
            None,
        )
        if location is not None:
            loc_dict = location.model_dump(exclude_none=True)
            if explicit_page is not None:
                if "slide" in loc_dict:
                    loc_dict["slide"] = explicit_page
                else:
                    loc_dict["page"] = explicit_page
            elif "page" not in loc_dict and "slide" not in loc_dict:
                resolved_page = resolve_canonical_page(
                    services.runtime.canonical_records(grant.document_version_id),
                    cite.get("quote"),
                    cite.get("source_spans", ()),
                )
                if resolved_page is not None:
                    loc_dict["page"] = resolved_page
            cite["location"] = loc_dict
        else:
            page = resolve_canonical_page(
                services.runtime.canonical_records(grant.document_version_id),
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
