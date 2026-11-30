"""Quiz generation job runner (§5.3 [3]-[7]).

Runs at background priority one model call at a time, so interactive tutor
turns are admitted between calls. Progress is reported per item and completed
items can be passed back in to resume after a restart without regenerating.
Output is draft items only (D1); persistence and teacher review are the AI
service's responsibility.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading

from ...pipeline import GroundedTaskPipeline
from ...runtime.sampling import derive_seed
from ...runtime.scheduler import P1_TEACHER, P2_BACKGROUND
from . import review
from .assemble import assemble, item_text, key_position_histogram, near_duplicates
from .blueprint import QuizSpec, fill_blueprint, in_scope
from .facts import cache_key, extract_facts
from .verify import ensure_type

JOB_VERSION = "quiz-job-1"


def _draft_id(job_id: str, slot_id: str) -> str:
    return "draft-" + hashlib.sha256(f"{job_id}\x1f{slot_id}".encode()).hexdigest()[:20]


def generate_item(pipeline: GroundedTaskPipeline, spec: QuizSpec, slot: dict, unit, facts: list, *,
                  job_id: str, seed: int | None = None, verify: str = "full",
                  priority: int = P2_BACKGROUND) -> dict:
    """Generate and check one slot. Also used for a teacher's REGENERATE (priority P1)."""
    item_spec = ensure_type(slot["type"])
    seed = slot["seed"] if seed is None else seed
    task_input = {"type": slot["type"], "level": slot["level"], "grade": spec.grade, "subject": spec.subject,
                  "language": spec.language, "distractor_count": spec.options.distractor_count,
                  "option_count": spec.options.option_count, "verify": verify,
                  "facts": [{"statement": f["statement"], "kind": f["kind"]} for f in facts]}
    result = pipeline.run(item_spec, task_input, [unit.evidence()], seed=seed, priority=priority)
    last = result.provenance[-1] if result.provenance else {}
    draft = {"id": _draft_id(job_id, slot["slot_id"]), "job_id": job_id, "slot_id": slot["slot_id"],
             "type": slot["type"], "level": slot["level"], "ku_id": unit.id, "fact_ids": slot["fact_ids"],
             "seed": seed, "attempts": result.attempts, "flags": result.flags,
             "item": result.value if result.ok else None,
             "error_code": None if result.ok else result.error_code,
             "provenance": {k: last.get(k) for k in ("task", "task_version", "model_sha256", "build_info",
                                                     "schema_sha256", "evidence_sha256", "sampling")},
             "generation_records": result.provenance, "status": review.GENERATED}
    status = (review.REJECTED_AUTO if not result.ok else review.FLAGGED if result.flags else review.PASSED)
    return review.transition(draft, status, status_at_generation=status)


def run_job(pipeline: GroundedTaskPipeline, spec: QuizSpec, units, *, job_id: str, seed: int | None = None,
            fact_cache=None, completed: dict | None = None, bank_texts=(), embed=None,
            verify: str = "full", progress=None, max_workers: int | None = None) -> dict:
    """Run one job. ``units`` must already be limited to documents the class may use.

    ``completed``: ``{slot_id: draft}`` from a previous run (resume).
    ``bank_texts``: ``(id, text)`` of the class's existing approved items, for dedup.
    ``progress(event: dict)``: called after facts and after every item.
    """
    if verify not in ("basic", "solver", "full"):
        raise ValueError("invalid_verify_level")
    if max_workers is not None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("invalid_max_workers")
        workers = max_workers
    else:
        slots = getattr(getattr(pipeline, "scheduler", None), "_slots", 1)
        workers = min(slots, 8) if type(slots) is int and slots >= 1 else 1
    seed = derive_seed(JOB_VERSION, job_id) if seed is None else seed
    units = [u for u in units if in_scope(u, spec.scope)]
    facts_by_ku, fact_errors = {}, {}
    non_exercise_units = [u for u in units if not u.exercise]
    uncached_units = []
    seen_cache_keys = set()
    for unit in non_exercise_units:
        key = cache_key(unit)
        if fact_cache is not None and key in fact_cache:
            facts_by_ku[unit.id] = list(fact_cache[key])
        elif key not in seen_cache_keys:
            seen_cache_keys.add(key)
            uncached_units.append(unit)
    if workers > 1 and len(uncached_units) > 1:
        extracted_by_key = {}
        with ThreadPoolExecutor(max_workers=min(workers, len(uncached_units)),
                                thread_name_prefix="rag-facts") as pool:
            futures = {
                cache_key(unit): pool.submit(
                    extract_facts, pipeline, unit, grade=spec.grade, subject=spec.subject, cache=None
                )
                for unit in uncached_units
            }
            try:
                for key, future in futures.items():
                    extracted_by_key[key] = future.result()
            except BaseException:
                for future in futures.values():
                    future.cancel()
                raise
        for unit in non_exercise_units:
            if unit.id in facts_by_ku:
                continue
            key = cache_key(unit)
            extracted = extracted_by_key[key]
            facts_by_ku[unit.id] = list(extracted["facts"])
            if fact_cache is not None and extracted["error_code"] is None:
                fact_cache[key] = list(extracted["facts"])
            if extracted["error_code"]:
                fact_errors[unit.id] = extracted["error_code"]
    else:
        for unit in non_exercise_units:
            if unit.id in facts_by_ku:
                continue
            extracted = extract_facts(pipeline, unit, grade=spec.grade, subject=spec.subject, cache=fact_cache)
            facts_by_ku[unit.id] = extracted["facts"]
            if extracted["error_code"]:
                fact_errors[unit.id] = extracted["error_code"]
    if progress:
        progress({"kind": "facts_ready", "units": len(units), "facts": sum(map(len, facts_by_ku.values()))})

    plan = fill_blueprint(spec, units, facts_by_ku, seed=seed)
    by_unit = {u.id: u for u in units}
    by_fact = {f["id"]: f for facts in facts_by_ku.values() for f in facts}
    completed = dict(completed or {})
    total_slots = len(plan["slots"])
    slot_drafts: list[dict | None] = [None] * total_slots
    pending_indices = []
    for index, slot in enumerate(plan["slots"]):
        if slot["slot_id"] in completed:
            slot_drafts[index] = completed[slot["slot_id"]]
        else:
            pending_indices.append(index)
    done_count = total_slots - len(pending_indices)
    if workers > 1 and len(pending_indices) > 1:
        progress_lock = threading.Lock()

        def run_slot(index: int) -> tuple[int, dict]:
            nonlocal done_count
            slot = plan["slots"][index]
            draft = generate_item(
                pipeline, spec, slot, by_unit[slot["ku_id"]],
                [by_fact[i] for i in slot["fact_ids"]], job_id=job_id, verify=verify,
            )
            if progress:
                with progress_lock:
                    done_count += 1
                    progress({"kind": "item_done", "slot_id": slot["slot_id"], "status": draft["status"],
                              "done": done_count, "total": total_slots, "draft": draft})
            return index, draft

        with ThreadPoolExecutor(max_workers=min(workers, len(pending_indices)),
                                thread_name_prefix="rag-quiz") as pool:
            futures = [pool.submit(run_slot, index) for index in pending_indices]
            try:
                for future in futures:
                    index, draft = future.result()
                    slot_drafts[index] = draft
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    else:
        for index in pending_indices:
            slot = plan["slots"][index]
            draft = generate_item(
                pipeline, spec, slot, by_unit[slot["ku_id"]],
                [by_fact[i] for i in slot["fact_ids"]], job_id=job_id, verify=verify,
            )
            slot_drafts[index] = draft
            if progress:
                done_count += 1
                progress({"kind": "item_done", "slot_id": slot["slot_id"], "status": draft["status"],
                          "done": done_count, "total": total_slots, "draft": draft})
    drafts = [draft for draft in slot_drafts if draft is not None]

    usable = [d for d in drafts if d["item"] is not None]
    duplicates = near_duplicates([(d["slot_id"], item_text(d["item"])) for d in usable], bank_texts, embed=embed)
    duplicate_of = {later: earlier for later, earlier, _ in duplicates}
    for position, draft in enumerate(drafts):
        if draft["slot_id"] in duplicate_of and draft["status"] in (review.PASSED, review.FLAGGED):
            drafts[position] = {**draft, "status": review.FLAGGED,
                                "flags": sorted(set(draft["flags"]) | {"near_duplicate"}),
                                "duplicate_of": duplicate_of[draft["slot_id"]]}
    layouts = assemble([d for d in drafts if d["status"] in (review.PASSED, review.FLAGGED)], seed=seed)
    counts = {}
    for draft in drafts:
        counts[draft["status"]] = counts.get(draft["status"], 0) + 1
    return {"version": JOB_VERSION, "job_id": job_id, "seed": seed, "drafts": drafts, "layouts": layouts,
            "shortages": plan["shortages"], "fact_errors": fact_errors, "status_counts": counts,
            "key_positions": key_position_histogram(layouts),
            "units": [u.summary() for u in units]}


def regenerate(pipeline, spec: QuizSpec, draft: dict, unit, facts, *, verify: str = "full") -> dict:
    """Teacher asked to regenerate one item: new seed, P1 priority, same slot."""
    if draft["status"] != review.REGENERATE:
        raise ValueError("draft_not_marked_for_regeneration")
    count = draft.get("regenerations", 0) + 1
    slot = {"slot_id": draft["slot_id"], "type": draft["type"], "level": draft["level"],
            "fact_ids": draft["fact_ids"], "seed": derive_seed(draft["seed"], "regenerate", count)}
    fresh = generate_item(pipeline, spec, slot, unit, facts, job_id=draft["job_id"], verify=verify,
                          priority=P1_TEACHER)
    return {**fresh, "regenerations": count, "previous_seed": draft["seed"]}
