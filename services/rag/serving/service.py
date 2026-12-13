"""Online RAG Query Service with fail-closed authorization, TTL state, and SSE streaming."""
from __future__ import annotations

import json
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterator

from ..pipeline import RagPipeline
from ..retrieval.conversation_compaction import (
    ConversationCompactor,
    compact_and_persist_safe,
    schedule_async_compaction,
)
from ..retrieval.conversation_state import (
    ConversationStateManager,
    ConversationStateQueryWriter,
)
from ..search.retrieval_plan import SearchRequest
from .resilience import CircuitOpenError, GeneratorOverloadedError
from .state_store import ConversationStateStore, InMemoryTTLStateStore


@dataclass(frozen=True)
class QueryRequestPayload:
    tenant_id: str
    user_id: str
    class_id: str
    query: str
    conversation_id: str | None = None
    scope_source_ids: tuple[str, ...] = ()
    authorized_document_ids: tuple[str, ...] | None = None


class OnlineRagService:
    """Production online serving facade over ``RagPipeline``.

    Enforces:
      - Fresh fail-closed authorization callback per request (and during pipeline checks).
      - Scoped TTL conversation state persistence (Redis or bounded memory).
      - Bounded latency metrics and upstream resilience reporting.
    """

    def __init__(
        self,
        pipeline: RagPipeline,
        *,
        authorizer: Callable[[str, str, str, tuple[str, ...]], set[str]],
        state_store: ConversationStateStore | None = None,
        compactor: ConversationCompactor | None = None,
        async_compaction: bool = True,
    ):
        if not isinstance(pipeline, RagPipeline):
            raise ValueError("pipeline must be a RagPipeline")
        if not callable(authorizer):
            raise ValueError("authorizer callback is required (fail-closed)")
        self.pipeline = pipeline
        self.authorizer = authorizer
        self.state_store = state_store or InMemoryTTLStateStore()
        self.compactor = compactor
        self.async_compaction = bool(async_compaction)
        self._lock = threading.Lock()
        self._latencies_ms: deque[float] = deque(maxlen=500)
        self._counts = {
            "total_requests": 0,
            "answered": 0,
            "misconception_corrected": 0,
            "needs_clarification": 0,
            "insufficient_evidence": 0,
            "generation_failed": 0,
            "overloaded_429": 0,
            "circuit_open_503": 0,
            "auth_denied_403": 0,
        }

    def _resolve_authorized(self, req: QueryRequestPayload) -> Callable[[], set[str]]:
        def _authorize() -> set[str]:
            ids = self.authorizer(req.tenant_id, req.user_id, req.class_id, req.scope_source_ids)
            if not isinstance(ids, (set, frozenset)):
                raise PermissionError("authorizer must return a set of authorized child IDs")
            return set(ids)

        # Verify upfront fail-closed before touching conversation state or retrieval.
        _authorize()
        return _authorize

    def query(self, req: QueryRequestPayload) -> dict:
        started = time.perf_counter()
        with self._lock:
            self._counts["total_requests"] += 1
        try:
            auth_cb = self._resolve_authorized(req)
        except PermissionError:
            with self._lock:
                self._counts["auth_denied_403"] += 1
            raise

        state_manager = None
        if req.conversation_id:
            loaded = self.state_store.load(req.tenant_id, req.user_id, req.conversation_id)
            state_manager = ConversationStateManager(state=loaded)

        search_req = SearchRequest(
            query=req.query,
            scope_source_ids=frozenset(req.scope_source_ids) if req.scope_source_ids else None,
        )
        try:
            # Attach per-request conversation writer when state is active and pipeline has no custom planner.
            orig_planner = self.pipeline.multihop_planner
            if state_manager is not None and orig_planner is None:
                # Avoid mutating shared pipeline state across concurrent threads: pass state directly.
                hint = state_manager.context_hint(include_snippets=False)
                writer = ConversationStateQueryWriter(state_manager)
                rewritten = writer.rewrite(search_req)
                if rewritten != search_req.query.strip():
                    search_req = SearchRequest(
                        query=rewritten,
                        context_hint=hint,
                        scope_source_ids=search_req.scope_source_ids,
                    )
                elif hint:
                    search_req = SearchRequest(
                        query=search_req.query,
                        context_hint=hint,
                        scope_source_ids=search_req.scope_source_ids,
                    )
            raw = self.pipeline.answer(
                search_req,
                authorize=auth_cb,
                conversation_state=state_manager,
            )
        except GeneratorOverloadedError:
            with self._lock:
                self._counts["overloaded_429"] += 1
            raise
        except CircuitOpenError:
            with self._lock:
                self._counts["circuit_open_503"] += 1
            raise
        except PermissionError:
            with self._lock:
                self._counts["auth_denied_403"] += 1
            raise

        turn_count = 0
        if state_manager is not None and req.conversation_id:
            snap = state_manager.snapshot()
            turn_count = snap.turn_count
            self.state_store.save(req.tenant_id, req.user_id, req.conversation_id, snap)
            if self.compactor is not None and self.compactor.should_compact(snap):
                if self.async_compaction:
                    schedule_async_compaction(
                        self.state_store,
                        self.compactor,
                        tenant_id=req.tenant_id,
                        user_id=req.user_id,
                        conversation_id=req.conversation_id,
                        snapshot=snap,
                    )
                else:
                    compact_and_persist_safe(
                        self.state_store,
                        self.compactor,
                        tenant_id=req.tenant_id,
                        user_id=req.user_id,
                        conversation_id=req.conversation_id,
                        snapshot=snap,
                    )

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        status = raw.get("status", "generation_failed")
        with self._lock:
            self._latencies_ms.append(latency_ms)
            if status in self._counts:
                self._counts[status] += 1

        return {
            "status": status,
            "answer": raw.get("answer", ""),
            "claims": raw.get("claims", []),
            "correction_note": raw.get("correction_note", ""),
            "general_knowledge_note": raw.get("general_knowledge_note", ""),
            "clarification_question": raw.get("clarification_question", ""),
            "media_refs": raw.get("media_refs", []),
            "returned_assets": raw.get("returned_assets", []),
            "conversation_turn": turn_count,
            "latency_ms": latency_ms,
            "math_tool": raw.get("trace", {}).get("math_tool"),
            "visual_evidence_attached": raw.get("trace", {}).get("visual_evidence_attached", []),
        }

    def stream_query(self, req: QueryRequestPayload) -> Iterator[str]:
        """Yield Server-Sent Events (SSE) frames for progressive UI rendering."""
        yield f"event: status\ndata: {json.dumps({'stage': 'retrieving'}, ensure_ascii=False)}\n\n"
        try:
            result = self.query(req)
        except GeneratorOverloadedError as exc:
            yield f"event: error\ndata: {json.dumps({'code': 429, 'detail': str(exc)}, ensure_ascii=False)}\n\n"
            return
        except CircuitOpenError as exc:
            yield f"event: error\ndata: {json.dumps({'code': 503, 'detail': str(exc)}, ensure_ascii=False)}\n\n"
            return
        except PermissionError as exc:
            yield f"event: error\ndata: {json.dumps({'code': 403, 'detail': str(exc)}, ensure_ascii=False)}\n\n"
            return
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'code': 500, 'detail': type(exc).__name__}, ensure_ascii=False)}\n\n"
            return

        if result.get("correction_note"):
            yield f"event: correction\ndata: {json.dumps({'correction_note': result['correction_note']}, ensure_ascii=False)}\n\n"
        for idx, claim in enumerate(result.get("claims", ()), 1):
            yield f"event: claim\ndata: {json.dumps({'index': idx, 'text': claim.get('text', ''), 'evidence': claim.get('evidence', [])}, ensure_ascii=False)}\n\n"
        if result.get("general_knowledge_note"):
            yield f"event: general_knowledge\ndata: {json.dumps({'general_knowledge_note': result['general_knowledge_note']}, ensure_ascii=False)}\n\n"
        if result.get("returned_assets"):
            yield f"event: media\ndata: {json.dumps({'media_refs': result['media_refs'], 'returned_assets': result['returned_assets']}, ensure_ascii=False)}\n\n"
        yield f"event: done\ndata: {json.dumps({'status': result['status'], 'answer': result['answer'], 'clarification_question': result['clarification_question'], 'conversation_turn': result['conversation_turn'], 'latency_ms': result['latency_ms']}, ensure_ascii=False)}\n\n"

    def delete_conversation(self, tenant_id: str, user_id: str, conversation_id: str) -> None:
        self.state_store.delete(tenant_id, user_id, conversation_id)

    def health(self) -> dict:
        with self._lock:
            lats = list(self._latencies_ms)
            counts = dict(self._counts)
        p50 = round(statistics.median(lats), 2) if lats else 0.0
        p95 = round(sorted(lats)[int(0.95 * (len(lats) - 1))], 2) if lats else 0.0
        gen_health = (
            self.pipeline.generator.health()
            if callable(getattr(self.pipeline.generator, "health", None))
            else {"adapter": type(self.pipeline.generator).__name__}
        )
        return {
            "status": "ok",
            "counts": counts,
            "latency_ms": {"p50": p50, "p95": p95},
            "generator": gen_health,
        }
