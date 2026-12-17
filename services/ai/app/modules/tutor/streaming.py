import asyncio
import concurrent.futures
import inspect
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

from rag.generation.contracts.errors import GenerationUnavailable
from rag.generation.pipeline import GenerationCancelled
from rag.generation.runtime.deadline import current_deadline, remaining
from rag.generation.runtime.scheduler import SchedulerBusy
from rag.generation.tasks.qa.step import StepSession
from rag.serving.cache_quota import QuotaExceededError
from sqlalchemy import select, update
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import error_fields, logger
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import DocumentPort, GrantSnapshot
from app.integrations.learning_client import LearningPort
from app.modules.tutor.canonical_fallback import ensure_canonical_cache
from app.modules.tutor.compaction import (
    maybe_schedule_compaction_on_finish,
    read_valid_memory_or_mark_dirty,
)
from app.modules.tutor.figure_reading import make_figure_reader
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus, TutorMode
from app.modules.tutor.reading_anchor import (
    extract_explicit_page,
    extract_reading_anchor,
    extract_structural_ref,
    has_local_deictic_ref,
)
from app.modules.tutor.service import (
    authorize_new_turn,
    build_condense_history_with_sources,
    extract_message_metadata,
    find_pinned_problem,
    owned_conversation,
    project_history_message,
    read_step_session,
    save_step_session,
    set_message_terminal_status,
    sse_message,
    step_session_sources_allowed,
)
from app.runtime.executor import cancel_when_released, operation_heartbeat
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime


def _accepts(function: Callable, name: str) -> bool:
    params = inspect.signature(function).parameters
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def sse_status(message_id: UUID, stage: str) -> bytes:
    payload = json.dumps({"message_id": str(message_id), "stage": stage}, separators=(",", ":"))
    return f"event: status\ndata: {payload}\n\n".encode()


def sse_delta(message_id: UUID, text: str) -> bytes:
    payload = json.dumps({"message_id": str(message_id), "text": text}, ensure_ascii=False, separators=(",", ":"))
    return f"event: delta\ndata: {payload}\n\n".encode()


def make_reauthorizer(
    loop: asyncio.AbstractEventLoop,
    authorize: Callable[[], Awaitable[GrantSnapshot]],
    initial: GrantSnapshot,
    *,
    timeout: float,
) -> Callable[[], GrantSnapshot]:
    """A thread-safe, blocking re-check of the turn's access, for use before a model call.

    It re-runs the full turn gate (Core access + ACTIVE, Learning D6, Document
    active grants) on the event loop and raises ``AppError(403)`` when any grant
    the turn started with is gone, so evidence of a revoked source is never sent
    to the model. A gate that cannot be verified fails closed (``503``).
    """

    def reauthorize() -> GrantSnapshot:
        eff_timeout = timeout
        left = remaining(current_deadline())
        if left is not None:
            if left <= 0:
                raise AppError(503)
            eff_timeout = min(timeout, left)
        future = asyncio.run_coroutine_threadsafe(authorize(), loop)
        try:
            current = future.result(eff_timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise AppError(503) from None
        if not set(initial.grants) <= set(current.grants):
            raise AppError(403)
        return current

    return reauthorize


@dataclass
class TurnResult:
    rendered: dict
    provenance: list[dict] = field(default_factory=list)
    step_session: StepSession | None = None


async def stream_turn(
    database: Database,
    runtime: RagRuntime,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    conversation_id: UUID,
    question: str,
    mode: TutorMode,
    correlation_id: str,
    generate: Callable[..., TurnResult],
    *,
    record_question: bool = True,
    enrich: Callable[[TurnResult, GrantSnapshot], Awaitable[None]] | None = None,
    retry_of_message_id: UUID | None = None,
    use_history: bool = False,
    require_step_session: bool = False,
) -> AsyncIterator[bytes]:
    """SSE body for a turn. The producer receives scope only from the backend gate."""
    if (
        retry_of_message_id is None
        and record_question
        and (not isinstance(question, str) or not 1 <= len(question.strip()) <= 8192)
    ):
        raise AppError(422)

    conversation = await owned_conversation(database, user, conversation_id)
    initial = await authorize_new_turn(
        core, document, learning, user, conversation.class_id, correlation_id
    )
    limiter = runtime.quota_limiter() if callable(getattr(runtime, "quota_limiter", None)) else None
    if limiter is not None:
        runtime_metrics = getattr(runtime, "metrics", None)
        try:
            await run_in_threadpool(
                limiter.check_and_consume, str(initial.school_id), str(user.id)
            )
        except QuotaExceededError as exc:
            if hasattr(runtime_metrics, "record_quota"):
                runtime_metrics.record_quota("rejected")
            raise AppError(
                429, headers={"Retry-After": str(exc.retry_after_seconds)}
            ) from None
        if hasattr(runtime_metrics, "record_quota"):
            runtime_metrics.record_quota("allowed")

    def begin() -> tuple[UUID, StepSession | None, str, list[dict[str, str]], dict[str, str] | None, dict | None]:
        with database.SessionLocal.begin() as session:
            row = session.get(Conversation, conversation.id, with_for_update=True)
            if row is None:
                raise AppError(404)
            existing = session.scalar(
                select(Message.id)
                .where(Message.conversation_id == row.id, Message.status == MessageStatus.STREAMING)
                .limit(1)
            )
            if existing is not None:
                raise AppError(409)
            effective_question = question
            history_before = None
            if retry_of_message_id is not None:
                target = session.scalar(
                    select(Message).where(
                        Message.id == retry_of_message_id,
                        Message.conversation_id == row.id,
                        Message.role == MessageRole.USER,
                    )
                )
                if target is None:
                    raise AppError(404)
                effective_question = question.strip() or (target.content or "").strip()
                if not 1 <= len(effective_question) <= 8192:
                    raise AppError(422)
                history_before = target.created_at
            history_limit = max(
                16, int(getattr(runtime.settings, "ai_compaction_min_messages", 8)) * 2
            )
            if use_history:
                history, history_source_ids = build_condense_history_with_sources(
                    session,
                    row.id,
                    initial.source_ids,
                    limit=history_limit,
                    exclude_message_id=retry_of_message_id,
                    before_created_at=history_before,
                )
                anchor_stmt = (
                    select(Message)
                    .where(
                        Message.conversation_id == row.id,
                        Message.role == MessageRole.ASSISTANT,
                        Message.rendered_payload_json.is_not(None),
                    )
                    .order_by(Message.created_at.desc())
                    .limit(2)
                )
                if retry_of_message_id is not None:
                    anchor_stmt = anchor_stmt.where(Message.id != retry_of_message_id)
                if history_before is not None:
                    anchor_stmt = anchor_stmt.where(Message.created_at < history_before)
                recent_assistant = list(reversed(session.scalars(anchor_stmt).all()))
                history_anchor = extract_reading_anchor(
                    [
                        {"role": "ASSISTANT", "rendered": m.rendered_payload_json}
                        for m in recent_assistant
                    ],
                    initial,
                )
            else:
                history, history_source_ids, history_anchor = [], frozenset(), None
            pinned_problem = (
                find_pinned_problem(
                    session,
                    row.id,
                    exclude_message_id=retry_of_message_id,
                    before_created_at=history_before,
                )
                if use_history
                else None
            )
            conversation_memory = (
                read_valid_memory_or_mark_dirty(row, initial.source_ids)
                if (
                    use_history
                    and retry_of_message_id is None
                    and bool(getattr(runtime.settings, "ai_compaction_enabled", True))
                )
                else None
            )
            step = (
                None
                if retry_of_message_id is not None
                else (read_step_session(row) if mode == TutorMode.STEP_BY_STEP else None)
            )
            if (
                step is not None
                and step.state not in ("SOLVED", "REVEALED")
                and not step_session_sources_allowed(step, initial.source_ids)
            ):
                if require_step_session:
                    raise AppError(403)
                step = None
                save_step_session(row, None)
            submitted_at = datetime.now(UTC)
            row.updated_at = submitted_at
            if record_question and retry_of_message_id is None:
                session.add(
                    Message(
                        conversation_id=row.id,
                        role=MessageRole.USER,
                        mode=mode,
                        status=MessageStatus.COMPLETED,
                        content=question,
                        created_at=submitted_at,
                    )
                )
            assistant = Message(
                conversation_id=row.id,
                role=MessageRole.ASSISTANT,
                mode=mode,
                status=MessageStatus.STREAMING,
                retry_of_message_id=retry_of_message_id,
                created_at=submitted_at + timedelta(microseconds=1),
            )
            session.add(assistant)
            session.flush()
            return (
                assistant.id,
                step,
                effective_question,
                history,
                history_source_ids,
                pinned_problem,
                conversation_memory,
                history_anchor,
            )

    (
        message_id,
        step,
        effective_question,
        history,
        history_source_ids,
        pinned_problem,
        conversation_memory,
        history_anchor,
    ) = await run_in_threadpool(begin)

    def finish(status: MessageStatus, result: TurnResult | None = None) -> Message:
        with database.SessionLocal.begin() as session:
            knowledge_type, step_number, total_steps = extract_message_metadata(
                result.rendered if result is not None else None
            )
            changed = set_message_terminal_status(
                session,
                conversation_id,
                message_id,
                status,
                rendered=result.rendered if result is not None else None,
                knowledge_type=knowledge_type,
                step_number=step_number,
                total_steps=total_steps,
            )
            if changed and result is not None:
                conv_row = session.get(Conversation, conversation_id)
                if (
                    retry_of_message_id is None and mode == TutorMode.STEP_BY_STEP
                ) or result.step_session is not None:
                    save_step_session(conv_row, result.step_session)
                if status == MessageStatus.COMPLETED and bool(
                    getattr(runtime.settings, "ai_compaction_enabled", True)
                ):
                    maybe_schedule_compaction_on_finish(
                        session,
                        conv_row,
                        min_messages=int(getattr(runtime.settings, "ai_compaction_min_messages", 8)),
                        every_messages=int(
                            getattr(runtime.settings, "ai_compaction_every_messages", 4)
                        ),
                    )
                save_provenance(session, result.provenance)
            return session.get(Message, message_id)

    def refresh() -> bool:
        with database.SessionLocal.begin() as session:
            return (
                session.scalar(
                    update(Message)
                    .where(Message.id == message_id, Message.status == MessageStatus.STREAMING)
                    .values(heartbeat_at=datetime.now(UTC))
                    .returning(Message.id)
                )
                is not None
            )

    def still_streaming() -> bool:
        with database.SessionLocal() as session:
            return (
                session.scalar(select(Message.status).where(Message.id == message_id))
                == MessageStatus.STREAMING
            )

    cancel_poll = min(
        1.5,
        max(0.2, float(getattr(runtime.settings, "ai_stale_operation_seconds", 60.0)) / 4.0),
    )

    with runtime.cancellations.track(message_id) as cancelled:
        terminal = False
        terminal_recorded = False
        failure_stage = "turn_setup"

        def record_terminal(outcome: str) -> None:
            nonlocal terminal_recorded
            if terminal_recorded:
                return
            terminal_recorded = True
            telemetry = getattr(runtime, "tutor_telemetry", None)
            if telemetry is not None:
                telemetry.record_terminal(outcome)

        try:
            # Announce only identifiers/status. Grounded claims are emitted after permissions are checked again.
            yield f'event: start\ndata: {{"message_id":"{message_id}"}}\n\n'.encode()
            if cancelled.is_set():
                message = await run_in_threadpool(finish, MessageStatus.STOPPED)
                record_terminal("stopped")
                terminal = True
                yield sse_message(project_history_message(message, frozenset()))
                return
            turn_deadline = time.monotonic() + float(
                getattr(runtime.settings, "ai_turn_deadline_seconds", 25.0)
            )
            async with (
                operation_heartbeat(runtime.settings.ai_stale_operation_seconds, refresh),
                cancel_when_released(cancel_poll, still_streaming, cancelled),
            ):
                stage_box: list[str | None] = [None]
                last_stage: str | None = None
                delta_box: list[str] = [""]
                last_delta = ""

                def set_stage(stage: str) -> None:
                    stage_box[0] = stage

                def set_delta(text: str) -> None:
                    delta_box[0] = text

                prefetched_corpora: dict[str, list] = {}
                cache_kwargs: dict = {}
                failure_stage = "canonical_cache"
                if _accepts(ensure_canonical_cache, "corpora_out"):
                    cache_kwargs["corpora_out"] = prefetched_corpora
                if _accepts(ensure_canonical_cache, "deadline"):
                    cache_kwargs["deadline"] = turn_deadline
                if _accepts(ensure_canonical_cache, "cancelled"):
                    cache_kwargs["cancelled"] = cancelled
                if _accepts(ensure_canonical_cache, "on_fetch_start"):
                    cache_kwargs["on_fetch_start"] = lambda: set_stage("retrieving")
                if _accepts(ensure_canonical_cache, "include_indexed"):
                    cache_kwargs["include_indexed"] = bool(
                        history_anchor is not None
                        or extract_explicit_page(effective_question) is not None
                        or extract_structural_ref(effective_question) is not None
                        or has_local_deictic_ref(effective_question)
                        or getattr(generate, "keywords", {}).get("viewport_page") is not None
                    )

                cache_task = asyncio.create_task(
                    ensure_canonical_cache(
                        database, runtime, document, initial, correlation_id, **cache_kwargs
                    )
                )
                try:
                    while not cache_task.done():
                        await asyncio.wait({cache_task}, timeout=0.1)
                        pending_stage = stage_box[0]
                        if (
                            pending_stage is not None
                            and pending_stage != last_stage
                            and not cancelled.is_set()
                            and not (
                                cache_task.done()
                                and (cache_task.cancelled() or cache_task.exception() is not None)
                            )
                        ):
                            last_stage = pending_stage
                            yield sse_status(message_id, pending_stage)
                    turn_canonical = await cache_task
                finally:
                    if not cache_task.done():
                        cache_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await cache_task
                pending_stage = stage_box[0]
                if (
                    pending_stage is not None
                    and pending_stage != last_stage
                    and not cancelled.is_set()
                ):
                    last_stage = pending_stage
                    yield sse_status(message_id, pending_stage)
                if cancelled.is_set():
                    raise GenerationCancelled()

                args = (effective_question, mode, step, initial, cancelled)
                if use_history:
                    args = (*args, history)
                gen_kwargs: dict = {}
                if _accepts(generate, "canonical_records"):
                    gen_kwargs["canonical_records"] = turn_canonical
                if "items" in prefetched_corpora and _accepts(generate, "corpora_list"):
                    gen_kwargs["corpora_list"] = prefetched_corpora["items"]
                if _accepts(generate, "deadline"):
                    gen_kwargs["deadline"] = turn_deadline
                if pinned_problem is not None and _accepts(generate, "pinned_problem"):
                    gen_kwargs["pinned_problem"] = pinned_problem
                if conversation_memory is not None and _accepts(generate, "conversation_memory"):
                    gen_kwargs["conversation_memory"] = conversation_memory
                if history_source_ids and _accepts(generate, "history_source_ids"):
                    gen_kwargs["history_source_ids"] = history_source_ids
                if history_anchor is not None and _accepts(generate, "history_anchor"):
                    gen_kwargs["history_anchor"] = history_anchor
                if _accepts(generate, "reauthorize"):
                    gen_kwargs["reauthorize"] = make_reauthorizer(
                        asyncio.get_running_loop(),
                        lambda: authorize_new_turn(
                            core, document, learning, user, conversation.class_id, correlation_id
                        ),
                        initial,
                        timeout=max(
                            1.0,
                            3 * float(getattr(runtime.settings, "ai_dependency_timeout_seconds", 3)),
                        ),
                    )
                if _accepts(generate, "figure_reader"):
                    reader = make_figure_reader(
                        asyncio.get_running_loop(),
                        runtime=runtime,
                        document=document,
                        database=database,
                        snapshot=initial,
                        correlation_id=correlation_id,
                        canonical_records=turn_canonical,
                        cancelled=cancelled,
                    )
                    if reader is not None:
                        gen_kwargs["figure_reader"] = reader
                if _accepts(generate, "on_status"):
                    gen_kwargs["on_status"] = set_stage
                if _accepts(generate, "on_delta"):
                    gen_kwargs["on_delta"] = set_delta
                gen_fn = partial(generate, **gen_kwargs) if gen_kwargs else generate
                failure_stage = "generation"
                run_task = asyncio.create_task(runtime.executor.run(gen_fn, *args))
                try:
                    while not run_task.done():
                        await asyncio.wait({run_task}, timeout=0.05)
                        pending_stage = stage_box[0]
                        if (
                            pending_stage is not None
                            and pending_stage != last_stage
                            and not cancelled.is_set()
                            and not (
                                run_task.done()
                                and (run_task.cancelled() or run_task.exception() is not None)
                            )
                        ):
                            last_stage = pending_stage
                            yield sse_status(message_id, pending_stage)
                        pending_delta = delta_box[0]
                        if (
                            pending_delta
                            and pending_delta != last_delta
                            and not cancelled.is_set()
                            and not (
                                run_task.done()
                                and (run_task.cancelled() or run_task.exception() is not None)
                            )
                        ):
                            last_delta = pending_delta
                            yield sse_delta(message_id, pending_delta)
                    result = await run_task
                finally:
                    if not run_task.done():
                        run_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await run_task
                final_stage = stage_box[0]
                if (
                    final_stage is not None
                    and final_stage != last_stage
                    and not cancelled.is_set()
                ):
                    last_stage = final_stage
                    yield sse_status(message_id, final_stage)
                if not cancelled.is_set() and enrich is not None:
                    yield sse_status(message_id, "locating")
                    failure_stage = "citation_enrichment"
                    enrich_params = inspect.signature(enrich).parameters
                    if "canonical_records" in enrich_params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in enrich_params.values()
                    ):
                        await enrich(result, initial, canonical_records=turn_canonical)
                    else:
                        await enrich(result, initial)
                failure_stage = "authorization_recheck"
                current = await authorize_new_turn(
                    core, document, learning, user, conversation.class_id, correlation_id
                )
            if not set(initial.grants) <= set(current.grants):
                raise AppError(403)
            if cancelled.is_set():
                failure_stage = "persistence"
                message = await run_in_threadpool(finish, MessageStatus.STOPPED)
                record_terminal("stopped")
            else:
                failure_stage = "persistence"
                message = await run_in_threadpool(finish, MessageStatus.COMPLETED, result)
                record_terminal("completed")
            terminal = True
            failure_stage = "response_projection"
            yield sse_message(project_history_message(message, current.source_ids))
        except (AppError, GenerationUnavailable, SchedulerBusy, GenerationCancelled) as exc:
            terminal_status = MessageStatus.STOPPED if cancelled.is_set() else MessageStatus.FAILED
            record_terminal("stopped" if cancelled.is_set() else "failed")
            logger.warning(
                "tutor_turn_failed",
                extra={**error_fields(exc), "failure_stage": failure_stage},
            )
            message = await run_in_threadpool(finish, terminal_status)
            terminal = True
            yield sse_message(project_history_message(message, frozenset()))
        except Exception as exc:  # noqa: BLE001 - every producer failure must end the turn as FAILED.
            # An unexpected engine error (bad index, encoder/reranker fault, changed
            # access inside retrieval) must not look like a user Stop nor cut the SSE
            # stream without a terminal event. Only exception types are logged.
            terminal_status = MessageStatus.STOPPED if cancelled.is_set() else MessageStatus.FAILED
            record_terminal("stopped" if cancelled.is_set() else "failed")
            logger.warning(
                "tutor_turn_failed",
                extra={**error_fields(exc), "failure_stage": failure_stage},
            )
            message = await run_in_threadpool(finish, terminal_status)
            terminal = True
            yield sse_message(project_history_message(message, frozenset()))
        finally:
            # A disconnect or failed producer must not leave the turn in STREAMING.
            if not terminal:
                cancelled.set()
                record_terminal("stopped")
                await asyncio.shield(asyncio.to_thread(finish, MessageStatus.STOPPED))
