import math
import re
from collections.abc import Iterable, Mapping

from rag.generation.registry import catalog
from sqlalchemy.orm import Session

from app.runtime.models import GenerationProvenance

_HASH = re.compile(r"[a-f0-9]{64}")
_TASKS = {(entry["name"], entry["version"]) for entry in catalog()} | {
    ("assignment.grade_hint", "assignment-grade-hint-1")
}
_CODES = frozenset(
    {
        "all_source_claims_dropped",
        "answered_with_missing_parts",
        "answer_in_stem",
        "answer_without_source_claim",
        "banned_option_phrase",
        "citation_id_not_in_evidence",
        "citation_quote_not_in_source_enum",
        "claim_dropped_by_judge",
        "claim_dropped_contradiction",
        "claim_dropped_guidance_only",
        "claim_dropped_lexical_gap",
        "computation_disconnected_from_stem",
        "computation_mismatch",
        "computation_not_evaluable",
        "computation_trivial",
        "correct_echoes_stem",
        "correct_option_longest",
        "deadline_exceeded",
        "distractor_entailed",
        "document_unavailable",
        "downgraded_to_partial",
        "duplicate_json_keys",
        "duplicate_options",
        "duplicate_statements",
        "edit_invalid_answer",
        "edit_invalid_blocks",
        "edit_invalid_distractors",
        "edit_invalid_key",
        "edit_invalid_statements",
        "edit_invalid_text",
        "edit_type_mismatch",
        "entailed_without_support_ids",
        "essay_answer_key_forbidden",
        "evidence_not_quotable",
        "exercise_dropped_lexical_gap",
        "exercise_item_type",
        "exercise_numbers_unchanged",
        "exercise_variant",
        "exercise_variant_unverified",
        "fact_dropped_lexical_gap",
        "false_statement_not_contradicted",
        "feedback_leaks_answer",
        "general_knowledge_disabled",
        "generation_not_complete",
        "generator_busy",
        "generator_unavailable",
        "grade_hint_contains_score",
        "hint_leaks_step_result",
        "insufficient_evidence_input",
        "invalid_accepted",
        "invalid_answer",
        "invalid_batch_judge_output",
        "invalid_citation_count",
        "invalid_citation_schema",
        "invalid_claim_text",
        "invalid_context",
        "invalid_expanded_query",
        "invalid_explanation",
        "invalid_fact_statement",
        "invalid_feedback",
        "invalid_generation_text",
        "invalid_grade_hint",
        "invalid_history",
        "invalid_json",
        "invalid_method",
        "invalid_misconception",
        "invalid_missing_part",
        "invalid_option",
        "invalid_problem",
        "invalid_question",
        "invalid_rubric",
        "invalid_standalone_question",
        "invalid_statement",
        "invalid_stem",
        "invalid_step_reply",
        "invalid_step_text",
        "invalid_student_answer",
        "invalid_support_id",
        "invalid_support_ids",
        "invalid_verdict",
        "judge_deadline_exceeded",
        "judge_error_claim_dropped",
        "judge_unavailable",
        "key_contradicts_evidence",
        "key_not_entailed",
        "key_number_not_in_source",
        "latex_unbalanced",
        "latex_unsupported",
        "meta_step_rejected",
        "missing_claim_verdict",
        "missing_perturbation",
        "near_duplicate",
        "negative_stem_auto_uppercased",
        "no_evidence",
        "non_self_contained",
        "option_count_mismatch",
        "option_length_imbalance",
        "prompt_over_budget",
        "query_truncated_for_embedding",
        "refusal_with_source_claim",
        "reply_leaks_answer",
        "reply_repeats_prior",
        "rerank_partial_fallback",
        "rerank_skipped_unavailable",
        "reranker_fallback_fusion",
        "reranker_fallback_rrf",
        "reranker_skipped_soft_deadline",
        "safety_blocked",
        "schema_violation",
        "sentence_unit_budget_exceeded",
        "short_answer_not_numeric",
        "soft_deadline_exceeded",
        "solver_disagrees",
        "solver_unavailable",
        "solver_undetermined",
        "source_quality_warning",
        "step_arithmetic_mismatch",
        "step_unconfirmed_loop_broken",
        "step_without_evidence",
        "tolerance_too_wide",
        "too_many_general_claims",
        "true_false_balance",
        "true_statement_contradicts_evidence",
        "true_statement_not_entailed",
        "true_statement_number_not_in_source",
        "unknown_figure",
        "unknown_item_type",
        "unknown_table",
        "visual_key_unverified",
    }
)


def _digest(value: object) -> str | None:
    return value if isinstance(value, str) and _HASH.fullmatch(value) else None


def _counter(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2_147_483_647 else None


def _milliseconds(value: object) -> int | None:
    if type(value) in (float, int) and 0 <= value <= 2_147_483 and math.isfinite(value):
        return round(value * 1000)
    return None


def _safe_code(value: object) -> str:
    return value if isinstance(value, str) and value in _CODES else "unclassified"


def _iter_provenance_records(records: Iterable[Mapping]) -> Iterable[Mapping]:
    seen_ids: set[int] = set()
    stack: list[Mapping] = list(reversed(list(records)))
    while stack:
        record = stack.pop()
        if not isinstance(record, Mapping):
            continue
        obj_id = id(record)
        if obj_id in seen_ids:
            continue
        seen_ids.add(obj_id)
        yield record
        deps = record.get("dependent_calls")
        if isinstance(deps, (list, tuple)) and deps:
            for dep in reversed(deps):
                if isinstance(dep, Mapping):
                    stack.append(dep)


def save_provenance(session: Session, records: Iterable[Mapping]) -> None:
    for record in _iter_provenance_records(records):
        task, version = record.get("task"), record.get("task_version")
        prompt, evidence = (
            _digest(record.get("prompt_sha256")),
            _digest(record.get("evidence_sha256")),
        )
        attempt = _counter(record.get("attempt"))
        if (
            not isinstance(task, str)
            or not isinstance(version, str)
            or (task, version) not in _TASKS
            or prompt is None
            or evidence is None
            or not attempt
        ):
            continue
        sampling = record.get("sampling")
        error = record.get("error_code")
        flags = record.get("flags")
        session.add(
            GenerationProvenance(
                task_name=task,
                task_version=version,
                prompt_sha256=prompt,
                evidence_sha256=evidence,
                raw_response_sha256=_digest(record.get("raw_response_sha256")),
                model_sha256=_digest(record.get("model_sha256")),
                seed=_counter(sampling.get("seed")) if isinstance(sampling, Mapping) else None,
                attempt=attempt,
                outcome="ok" if record.get("outcome") == "ok" else "rejected",
                error_code=_safe_code(error) if error is not None else None,
                flags_json=sorted({_safe_code(flag) for flag in flags})
                if isinstance(flags, (list, tuple))
                else [],
                prompt_tokens=_counter(record.get("prompt_tokens")),
                completion_tokens=_counter(record.get("completion_tokens")),
                waited_ms=_milliseconds(record.get("queue_wait_seconds")),
                latency_ms=_milliseconds(record.get("seconds")),
            )
        )
