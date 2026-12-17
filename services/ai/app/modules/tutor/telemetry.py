from __future__ import annotations

from collections import deque
from threading import Lock

_LATENCY_WINDOW = 500

_MODES = frozenset({"quick_qa", "step_by_step", "meta", "decline", "unknown"})
_STATUSES = frozenset({"completed", "failed", "stopped", "unknown"})
_PATHS = frozenset(
    {
        "dense_rerank",
        "dense_no_rerank",
        "bm25_fallback",
        "global_summary",
        "multidoc_synthesis",
        "answer_cache",
        "no_sources",
        "step_fast_path",
        "meta_decline",
        "unknown",
    }
)
_RERANK_OUTCOMES = frozenset(
    {
        "applied",
        "applied_partial",
        "skipped_unavailable",
        "failed_fallback_rrf",
        "failed_fallback_fusion",
        "not_applicable",
    }
)
_STEP_EVENTS = frozenset(
    {
        "step_started",
        "hint",
        "step_hint",
        "solution",
        "step_correct",
        "step_incorrect",
        "step_partially_correct",
        "step_revealed",
        "step_unconfirmed",
        "step_unconfirmed_loop_broken",
        "side_question",
        "check_unavailable",
    }
)
_REFUSAL_REASONS = frozenset(
    {
        "no_grounded_answer",
        "no_authorized_sources",
        "no_evidence",
        "insufficient_evidence_input",
        "off_topic",
        "out_of_scope",
        "safety_blocked",
        "document_unavailable",
        "clarification_needed",
        "prompt_injection",
        "deadline_exceeded",
        "generator_busy",
        "generator_unavailable",
        "judge_deadline_exceeded",
        "judge_unavailable",
        "insufficient_evidence",
        "verification_failed",
        "generation_not_complete",
        "schema_violation",
        "generation_failed",
        "invalid_json",
        "prompt_budget_exceeded",
        "source_work_budget_exceeded",
        "snippet_budget_exceeded",
        "sentence_unit_budget_exceeded",
        "no_eligible_quote_snippet",
        "claim_dropped_by_judge",
        "claim_dropped_lexical_gap",
        "claim_dropped_guidance_only",
        "claim_dropped_contradiction",
    }
)


def _bucket(value: str | None, allowed: frozenset[str], default: str = "other") -> str:
    if not value:
        return default
    cleaned = str(value).strip().lower()
    return cleaned if cleaned in allowed else default


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * pct
    lower = int(idx)
    upper = min(lower + 1, len(ordered) - 1)
    frac = idx - lower
    val = ordered[lower] * (1.0 - frac) + ordered[upper] * frac
    return round(val, 2)


def _latency_summary(samples: deque[float]) -> dict[str, float | int]:
    values = list(samples)
    return {
        "count": len(values),
        "p50_ms": _percentile(values, 0.50),
        "p95_ms": _percentile(values, 0.95),
    }


class TutorTelemetry:
    """Thread-safe, K5-compliant aggregate telemetry (enum counters and latencies only)."""

    def __init__(self, *, window_size: int = _LATENCY_WINDOW) -> None:
        self._lock = Lock()
        self._window_size = max(1, int(window_size))
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._turns_recorded = 0
            self._turns_by_status: dict[str, int] = {}
            self._turns_by_mode: dict[str, int] = {}
            self._turns_by_path: dict[str, int] = {}
            self._refusal_reasons: dict[str, int] = {}
            self._rerank_outcomes: dict[str, int] = {}
            self._step_events: dict[str, int] = {}
            self._guard_counters: dict[str, int] = {
                "query_truncated_for_embedding": 0,
                "judge_claim_dropped": 0,
                "judge_deadline_exceeded": 0,
                "judge_unavailable": 0,
                "lexical_claim_dropped": 0,
                "guidance_claim_dropped": 0,
                "fallback_triggered": 0,
                "condense_called": 0,
                "step_unconfirmed_loop_broken": 0,
                "off_task_rerouted": 0,
                "side_question_kept": 0,
            }
            self._turn_ms: deque[float] = deque(maxlen=self._window_size)
            self._retrieval_ms: deque[float] = deque(maxlen=self._window_size)
            self._generation_ms: deque[float] = deque(maxlen=self._window_size)

    def record_turn(
        self,
        *,
        mode: str = "unknown",
        path: str = "unknown",
        refusal_reason: str | None = None,
        rerank_status: str | None = None,
        step_event: str | None = None,
        turn_ms: float | None = None,
        retrieval_ms: float | None = None,
        generation_ms: float | None = None,
        truncated_queries: int = 0,
        judge_dropped: int = 0,
        judge_deadline: bool = False,
        judge_unavailable: bool = False,
        lexical_dropped: int = 0,
        guidance_dropped: int = 0,
        fallback_used: bool = False,
        condensed: bool = False,
        step_loop_broken: bool = False,
        off_task_rerouted: bool = False,
        side_question_kept: bool = False,
    ) -> None:
        mode_key = _bucket(mode, _MODES, default="unknown")
        path_key = _bucket(path, _PATHS, default="unknown")
        rerank_key = _bucket(rerank_status, _RERANK_OUTCOMES, default="not_applicable") if rerank_status else None
        step_key = _bucket(step_event, _STEP_EVENTS, default="other") if step_event else None
        refusal_key = _bucket(refusal_reason, _REFUSAL_REASONS, default="other") if refusal_reason else None

        with self._lock:
            self._turns_recorded += 1
            self._turns_by_mode[mode_key] = self._turns_by_mode.get(mode_key, 0) + 1
            self._turns_by_path[path_key] = self._turns_by_path.get(path_key, 0) + 1
            if refusal_key is not None:
                self._refusal_reasons[refusal_key] = self._refusal_reasons.get(refusal_key, 0) + 1
            if rerank_key is not None:
                self._rerank_outcomes[rerank_key] = self._rerank_outcomes.get(rerank_key, 0) + 1
            if step_key is not None:
                self._step_events[step_key] = self._step_events.get(step_key, 0) + 1

            self._guard_counters["query_truncated_for_embedding"] += max(0, int(truncated_queries))
            self._guard_counters["judge_claim_dropped"] += max(0, int(judge_dropped))
            self._guard_counters["lexical_claim_dropped"] += max(0, int(lexical_dropped))
            self._guard_counters["guidance_claim_dropped"] += max(0, int(guidance_dropped))
            if judge_deadline:
                self._guard_counters["judge_deadline_exceeded"] += 1
            if judge_unavailable:
                self._guard_counters["judge_unavailable"] += 1
            if fallback_used:
                self._guard_counters["fallback_triggered"] += 1
            if condensed:
                self._guard_counters["condense_called"] += 1
            if step_loop_broken:
                self._guard_counters["step_unconfirmed_loop_broken"] += 1
            if off_task_rerouted:
                self._guard_counters["off_task_rerouted"] += 1
            if side_question_kept:
                self._guard_counters["side_question_kept"] += 1

            if turn_ms is not None and turn_ms >= 0.0:
                self._turn_ms.append(float(turn_ms))
            if retrieval_ms is not None and retrieval_ms >= 0.0:
                self._retrieval_ms.append(float(retrieval_ms))
            if generation_ms is not None and generation_ms >= 0.0:
                self._generation_ms.append(float(generation_ms))

    def record_terminal(self, status: str) -> None:
        status_key = _bucket(status, _STATUSES, default="unknown")
        with self._lock:
            self._turns_by_status[status_key] = self._turns_by_status.get(status_key, 0) + 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "turns_recorded": self._turns_recorded,
                "turns_by_status": dict(self._turns_by_status),
                "turns_by_mode": dict(self._turns_by_mode),
                "turns_by_path": dict(self._turns_by_path),
                "refusal_reasons": dict(self._refusal_reasons),
                "rerank_outcomes": dict(self._rerank_outcomes),
                "step_events": dict(self._step_events),
                "guard_counters": dict(self._guard_counters),
                "latency": {
                    "turn": _latency_summary(self._turn_ms),
                    "retrieval": _latency_summary(self._retrieval_ms),
                    "generation": _latency_summary(self._generation_ms),
                },
            }
