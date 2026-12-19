"""TaskSpec and the shared Grounded Task pipeline (architecture §3.3).

    Pack (BudgetPlanner) -> schema on packed evidence -> slot (scheduler)
      -> Generate (grammar) -> parse + schema re-check -> Validate -> Verify
      -> retry with seed+1 | fail soft -> provenance per attempt

The engine is pure: it never calls Core/Document/Learning. Callers hand it
evidence already filtered by the class's current grants, and run the access
gates (Core access, Document grants, D6, H5) before calling it.
"""
from __future__ import annotations

import inspect
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .contracts.citations import SourceBoundSchemaError
from .contracts.errors import (
    ContractError,
    GenerationUnavailable,
    TransientGenerationError,
    parse_json_object,
)
from .contracts.evidence import evidence_fingerprint, sentence_cut, truncate_item
from .contracts.schema_subset import SchemaViolation, check
from .runtime.budget import (
    TRIM_DROP_TAIL,
    TRIM_NONE,
    TRIM_SENTENCES,
    BudgetError,
    BudgetPlanner,
)
from .runtime.deadline import (
    MIN_CALL_SECONDS,
    DeadlineExceeded,
    current_deadline,
    deadline_scope,
)
from .runtime.provenance import generation_record, sha256_json
from .runtime.sampling import SamplingProfile, derive_seed
from .runtime.scheduler import (
    P0_INTERACTIVE,
    SchedulerBusy,
    SlotCancelled,
    SlotScheduler,
)


class GenerationCancelled(RuntimeError):
    """The caller cancelled an in-flight generation task."""


@dataclass
class Verdict:
    """What a verifier decided. ``reject`` triggers a retry (or final failure)."""

    value: Any
    flags: list = field(default_factory=list)
    reject: str | None = None


@dataclass(frozen=True)
class TaskSpec:
    name: str
    version: str
    profile: SamplingProfile
    max_new_tokens: int
    build_messages: Callable[[dict, list], list]
    build_schema: Callable[[dict, list], dict]
    validate: Callable[[dict, dict, list], Any]
    verifiers: Sequence[Callable[[Any, RunContext], Verdict]] = ()
    max_attempts: int = 1
    trim: str = TRIM_DROP_TAIL
    min_evidence: int = 1
    retry_hint: Callable[[str], str | None] | None = None

    def __post_init__(self):
        if not self.name or not self.version or not 16 <= self.max_new_tokens <= 8192 or not 1 <= self.max_attempts <= 5:
            raise ValueError("invalid task spec")


@dataclass
class RunContext:
    pipeline: GroundedTaskPipeline
    spec: TaskSpec
    task_input: dict
    evidence: list
    seed: int
    priority: int
    wait_timeout: float | None
    cancelled: Any = None
    deadline: float | None = None
    dependent_provenance: list = field(default_factory=list)

    def run(self, spec: TaskSpec, task_input: dict, evidence, *, seed: int | None = None):
        """Run a dependent task (judge, solver) at the caller's priority and absolute deadline."""
        sub = self.pipeline.run(spec, task_input, evidence, seed=seed, priority=self.priority,
                                wait_timeout=self.wait_timeout, cancelled=self.cancelled,
                                deadline=self.deadline)
        self.dependent_provenance.extend(sub.provenance)
        self.dependent_provenance.extend(sub.dependent_provenance)
        return sub


@dataclass
class TaskResult:
    task: str
    version: str
    ok: bool
    value: Any = None
    flags: list = field(default_factory=list)
    error_code: str | None = None
    attempts: int = 0
    seed: int | None = None
    evidence: list = field(default_factory=list)
    dropped_evidence_ids: tuple = ()
    truncated_evidence_ids: tuple = ()
    provenance: list = field(default_factory=list)
    dependent_provenance: list = field(default_factory=list)


class GroundedTaskPipeline:
    def __init__(self, generator, *, scheduler: SlotScheduler | None = None, margin: int = 64):
        self.generator = generator
        self.scheduler = scheduler or SlotScheduler(1)
        self.planner = BudgetPlanner(generator.count_messages, generator.context_tokens, margin)
        try:
            params = inspect.signature(generator.generate).parameters
        except (AttributeError, TypeError, ValueError):
            params = {}
        self._generator_takes_timeout = "timeout" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        self._generator_takes_retry_transient = (
            "retry_transient" in params and "transient_attempt" in params
        ) or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _time_left(self, deadline: float | None) -> float | None:
        """Seconds left before ``deadline``; raises once a call can no longer finish."""
        if deadline is None:
            return None
        left = deadline - time.monotonic()
        if left < MIN_CALL_SECONDS:
            raise DeadlineExceeded()
        return left

    def run(self, spec: TaskSpec, task_input: dict, evidence=(), *, seed: int | None = None,
            priority: int = P0_INTERACTIVE, wait_timeout: float | None = None,
            cancelled=None, deadline: float | None = None) -> TaskResult:
        """Run one task. Quality failures return ``ok=False``; runtime failures raise.

        ``wait_timeout`` bounds the wait for a slot. ``deadline`` (absolute
        ``time.monotonic()``; defaults to the thread's ``deadline_scope``) bounds the
        whole task: slot wait, every attempt's inference and dependent judges.

        Raises ``SchedulerBusy`` when the slot is not free within ``wait_timeout``,
        ``DeadlineExceeded`` when the deadline passes, and ``GenerationUnavailable``
        when the server fails.
        """
        if deadline is None:
            deadline = current_deadline()
        if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                                     or not math.isfinite(deadline)):
            raise ValueError("invalid deadline")
        ceiling = getattr(self.generator, "output_ceiling", None)
        if ceiling is not None and spec.max_new_tokens > ceiling:
            # Deployment error, not a model failure: construct LlamaGenerator with
            # output_ceiling >= the largest spec (768 for true/false clusters).
            raise ValueError(f"{spec.name} needs max_new_tokens={spec.max_new_tokens} > adapter ceiling {ceiling}")
        if cancelled is not None and cancelled.is_set():
            raise GenerationCancelled()
        evidence = list(evidence)
        result = TaskResult(spec.name, spec.version, ok=False)
        if len(evidence) < spec.min_evidence:
            result.error_code = "insufficient_evidence_input"
            return result
        reserved_output = (
            self.generator.effective_max_new_tokens(spec.max_new_tokens)
            if hasattr(self.generator, "effective_max_new_tokens")
            else spec.max_new_tokens
        )
        self._time_left(deadline)
        try:
            with deadline_scope(deadline):
                packed = self.planner.pack(lambda ev: spec.build_messages(task_input, ev), evidence,
                                           reserved_output, trim=spec.trim, min_items=spec.min_evidence)
        except BudgetError:
            result.error_code = "prompt_over_budget"
            return result
        except SourceBoundSchemaError:
            result.error_code = "evidence_not_quotable"
            return result
        except TimeoutError as error:
            if deadline is not None and time.monotonic() >= deadline - MIN_CALL_SECONDS:
                raise DeadlineExceeded() from error
            raise GenerationUnavailable() from error
        except OSError as error:
            raise GenerationUnavailable() from error
        messages = packed.messages
        ev = list(packed.evidence)
        dropped_ids = list(packed.dropped_ids)
        truncated_ids = list(packed.truncated_ids)
        prompt_tokens = packed.prompt_tokens
        try:
            schema = spec.build_schema(task_input, ev)
        except SourceBoundSchemaError:
            result.error_code = "evidence_not_quotable"
            return result
        if hasattr(self.generator, "count_request_tokens"):
            limit = self.planner.available(reserved_output)
            with deadline_scope(deadline):
                while True:
                    self._time_left(deadline)
                    try:
                        actual_tokens = self.generator.count_request_tokens(messages, schema)
                    except TimeoutError as error:
                        if deadline is not None and time.monotonic() >= deadline - MIN_CALL_SECONDS:
                            raise DeadlineExceeded() from error
                        raise GenerationUnavailable() from error
                    except OSError as error:
                        raise GenerationUnavailable() from error
                    if actual_tokens <= limit:
                        prompt_tokens = actual_tokens
                        break
                    if spec.trim == TRIM_NONE:
                        result.error_code = "prompt_over_budget"
                        return result
                    if len(ev) > max(spec.min_evidence, 1):
                        dropped_ids.append(ev.pop()["id"])
                    elif spec.trim == TRIM_SENTENCES and ev:
                        last = ev[-1]
                        target = int(len(last["text"]) * max(0.05, (limit / actual_tokens) * 0.95))
                        cut = sentence_cut(last["text"], min(target, len(last["text"]) - 1))
                        if cut < 16 or cut >= len(last["text"]):
                            result.error_code = "prompt_over_budget"
                            return result
                        try:
                            trimmed = truncate_item(last, cut)
                        except ValueError:
                            result.error_code = "prompt_over_budget"
                            return result
                        if len(trimmed["text"]) >= len(last["text"]):
                            result.error_code = "prompt_over_budget"
                            return result
                        ev[-1] = trimmed
                        if last["id"] not in truncated_ids:
                            truncated_ids.append(last["id"])
                    else:
                        result.error_code = "prompt_over_budget"
                        return result
                    try:
                        messages = spec.build_messages(task_input, ev)
                        schema = spec.build_schema(task_input, ev)
                    except SourceBoundSchemaError:
                        result.error_code = "evidence_not_quotable"
                        return result
        fingerprint = evidence_fingerprint(ev)
        base_seed = seed if seed is not None else derive_seed(
            spec.name, spec.version, sha256_json(task_input), fingerprint["evidence_sha256"])
        result.seed, result.evidence = base_seed, ev
        result.dropped_evidence_ids, result.truncated_evidence_ids = tuple(dropped_ids), tuple(truncated_ids)
        identity = getattr(self.generator, "identity", {}) or {}

        last_error_code: str | None = None
        budget_limit = self.planner.available(reserved_output)
        for attempt in range(spec.max_attempts):
            if cancelled is not None and cancelled.is_set():
                raise GenerationCancelled()
            attempt_messages = messages
            attempt_prompt_tokens = prompt_tokens
            if attempt > 0 and last_error_code and spec.retry_hint is not None:
                hint = spec.retry_hint(last_error_code)
                if hint:
                    if messages and messages[0].get("role") == "system":
                        candidate_messages = [
                            {**messages[0], "content": f"{messages[0]['content']}\n\nRETRY FEEDBACK: {hint}"},
                            *messages[1:],
                        ]
                    else:
                        candidate_messages = [{"role": "system", "content": f"RETRY FEEDBACK: {hint}"}, *messages]
                    try:
                        with deadline_scope(deadline):
                            if hasattr(self.generator, "count_request_tokens"):
                                cand_tokens = self.generator.count_request_tokens(
                                    candidate_messages, schema
                                )
                            else:
                                cand_tokens = self.planner.count_messages(candidate_messages)
                        if cand_tokens <= budget_limit:
                            attempt_messages = candidate_messages
                            attempt_prompt_tokens = cand_tokens
                    except TimeoutError as error:
                        if deadline is not None and time.monotonic() >= deadline - MIN_CALL_SECONDS:
                            raise DeadlineExceeded() from error
                    except OSError:
                        pass
            call_seed = (base_seed + attempt) & 0x7FFFFFFF
            raw = None
            total_wait = 0.0
            for transient_try in range(4):
                if cancelled is not None and cancelled.is_set():
                    raise GenerationCancelled()
                left = self._time_left(deadline)
                slot_timeout = wait_timeout if left is None else (
                    left if wait_timeout is None else min(wait_timeout, left))
                try:
                    with self.scheduler.slot(priority, slot_timeout, cancelled=cancelled) as lease:
                        total_wait += lease.waited_seconds
                        if cancelled is not None and cancelled.is_set():
                            raise GenerationCancelled()
                        left = self._time_left(deadline)
                        call_kwargs = {"profile": spec.profile, "max_new_tokens": spec.max_new_tokens,
                                       "seed": call_seed}
                        if left is not None and self._generator_takes_timeout:
                            call_kwargs["timeout"] = left
                        if self._generator_takes_retry_transient:
                            call_kwargs["retry_transient"] = False
                            call_kwargs["transient_attempt"] = transient_try
                        try:
                            raw = self.generator.generate(attempt_messages, schema, **call_kwargs)
                        except TransientGenerationError:
                            raise
                        except TimeoutError as error:
                            if deadline is not None and time.monotonic() >= deadline - MIN_CALL_SECONDS:
                                raise DeadlineExceeded() from error
                            raise GenerationUnavailable() from error
                        except (OSError, ValueError) as error:
                            raise GenerationUnavailable() from error
                    break
                except TransientGenerationError as error:
                    if transient_try >= 3:
                        raise GenerationUnavailable() from error
                    delay = max(0.0, float(error.retry_after))
                    if deadline is not None and time.monotonic() + delay >= deadline - MIN_CALL_SECONDS:
                        raise DeadlineExceeded() from error
                    if cancelled is not None and hasattr(cancelled, "wait"):
                        if cancelled.wait(delay):
                            raise GenerationCancelled() from None
                    elif delay > 0:
                        time.sleep(delay)
                except SlotCancelled:
                    raise GenerationCancelled() from None
                except SchedulerBusy:
                    if deadline is not None and slot_timeout == left and time.monotonic() >= deadline - MIN_CALL_SECONDS:
                        raise DeadlineExceeded() from None
                    raise
            result.attempts = attempt + 1
            flags, code, value = [], None, None
            context: RunContext | None = None
            try:
                if raw.get("finish_reason") != "stop":
                    raise ContractError("generation_not_complete")
                parsed = parse_json_object(raw.get("text"))
                try:
                    check(parsed, schema)
                except SchemaViolation:
                    raise ContractError("schema_violation") from None
                value = spec.validate(parsed, task_input, ev)
                context = RunContext(self, spec, task_input, ev, call_seed, priority, wait_timeout,
                                     cancelled=cancelled, deadline=deadline)
                for verifier in spec.verifiers:
                    verdict = verifier(value, context)
                    value = verdict.value
                    flags.extend(verdict.flags)
                    if verdict.reject:
                        raise ContractError(verdict.reject)
            except ContractError as error:
                code = error.code
            dep_calls = list(context.dependent_provenance) if context is not None else []
            if dep_calls:
                result.dependent_provenance.extend(dep_calls)
            result.provenance.append(generation_record(
                task=spec.name, task_version=spec.version, schema=schema, messages=attempt_messages,
                evidence_fingerprint=fingerprint, generator_identity=identity,
                sampling=spec.profile.describe(call_seed), max_new_tokens=spec.max_new_tokens,
                attempt=attempt + 1, raw=raw, outcome="ok" if code is None else "rejected",
                error_code=code, flags=flags, waited_seconds=total_wait,
                prompt_tokens=attempt_prompt_tokens, dependent_calls=dep_calls))
            if code is None:
                result.ok, result.value, result.flags, result.error_code = True, value, sorted(set(flags)), None
                return result
            last_error_code = code
            result.error_code, result.flags = code, sorted(set(flags))
        return result


__all__ = [
    "DeadlineExceeded",
    "GenerationCancelled",
    "GenerationUnavailable",
    "GroundedTaskPipeline",
    "RunContext",
    "SchedulerBusy",
    "TaskResult",
    "TaskSpec",
    "Verdict",
]
