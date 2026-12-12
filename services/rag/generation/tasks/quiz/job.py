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
import re
import threading

from ...pipeline import GroundedTaskPipeline
from ...runtime.sampling import derive_seed
from ...runtime.scheduler import P1_TEACHER, P2_BACKGROUND
from . import review
from .assemble import assemble, item_text, key_position_histogram, near_duplicates
from .blueprint import QuizSpec, fill_blueprint, in_scope, topic_tokens
from .facts import cache_key, extract_facts
from .knowledge_units import section_matches
from .verify import ensure_type

JOB_VERSION = "quiz-job-1"

# Facts are extracted on demand: per matrix row, one batch of
# max(count * FACT_BATCH_PER_ITEM, FACT_BATCH_MIN) units, then further batches
# only for rows the blueprint still cannot fill.
FACT_BATCH_PER_ITEM = 3
FACT_BATCH_MIN = 6
_TOC_DOTS_RE = re.compile(r"(?:\.\s*){5,}|(?:\.\s*){4,}\s*\d{1,4}\b")


def is_content_rich(unit) -> bool:
    """True for prose-sized units that are not a table of contents."""
    text = unit.text
    return (len(text) >= 180 and len(_TOC_DOTS_RE.findall(text)) < 2
            and "mục lục" not in text.casefold())


def _spread_order(n: int) -> list[int]:
    """Indices 0..n-1 in bit-reversed order: every prefix is spread across the range."""
    if n <= 2:
        return list(range(n))
    bits = (n - 1).bit_length()
    order = sorted(range(1 << bits), key=lambda i: int(format(i, f"0{bits}b")[::-1], 2))
    return [i for i in order if i < n]


def rank_units_for_facts(units, *, focus_topic: str | None = None) -> list:
    """Order units for fact extraction.

    Content-rich units come before short or table-of-contents units; within
    each group units that mention the teacher's focus topic come first; ties
    keep an order spread evenly over the document instead of its first pages.
    """
    units = list(units)
    spread = [units[i] for i in _spread_order(len(units))]
    focus = topic_tokens(focus_topic)
    if not focus:
        return sorted(spread, key=lambda u: not is_content_rich(u))
    overlap = {u.id: len(focus & topic_tokens(u.text)) for u in spread}
    return sorted(spread, key=lambda u: (not is_content_rich(u), -overlap[u.id]))


def _draft_id(job_id: str, slot_id: str) -> str:
    return "draft-" + hashlib.sha256(f"{job_id}\x1f{slot_id}".encode()).hexdigest()[:20]


def generate_item(pipeline: GroundedTaskPipeline, spec: QuizSpec, slot: dict, unit, facts: list, *,
                  job_id: str, seed: int | None = None, verify: str = "full",
                  priority: int = P2_BACKGROUND, use_sentence_ids: bool = False,
                  focus_topic: str | None = None) -> dict:
    """Generate and check one slot. Also used for a teacher's REGENERATE (priority P1)."""
    item_spec = ensure_type(slot["type"], use_sentence_ids=use_sentence_ids)
    seed = slot["seed"] if seed is None else seed
    task_input = {"type": slot["type"], "level": slot["level"], "grade": spec.grade, "subject": spec.subject,
                  "language": spec.language, "distractor_count": spec.options.distractor_count,
                  "option_count": spec.options.option_count, "verify": verify,
                  "facts": [{"statement": f["statement"], "kind": f["kind"]} for f in facts]}
    if isinstance(focus_topic, str) and focus_topic.strip():
        task_input["focus_topic"] = focus_topic.strip()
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
            verify: str = "full", progress=None, max_workers: int | None = None,
            use_sentence_ids: bool = False, matched_units_by_row: dict[int, list] | None = None,
            focus_topic: str | None = None, allow_fact_reuse: bool = False) -> dict:
    """Run one job. ``units`` must already be limited to documents the class may use.

    ``completed``: ``{slot_id: draft}`` from a previous run (resume).
    ``bank_texts``: ``(id, text)`` of the class's existing approved items, for dedup.
    ``progress(event: dict)``: called after facts and after every item.
    ``focus_topic``: teacher's focus hint; defaults to ``spec.focus_topic``.

    Facts are extracted lazily: cached units first, then per matrix row a batch
    of ``max(count * FACT_BATCH_PER_ITEM, FACT_BATCH_MIN)`` ranked units, and
    another batch only for rows the blueprint still cannot fill.
    """
    if verify not in ("basic", "solver", "batched", "full"):
        raise ValueError("invalid_verify_level")
    if max_workers is not None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("invalid_max_workers")
        workers = max_workers
    else:
        slots = getattr(getattr(pipeline, "scheduler", None), "_slots", 1)
        workers = min(slots, 8) if type(slots) is int and slots >= 1 else 1
    seed = derive_seed(JOB_VERSION, job_id) if seed is None else seed
    if focus_topic is None:
        focus_topic = spec.focus_topic
    units = [u for u in units if in_scope(u, spec.scope)]
    facts_by_ku, fact_errors = {}, {}

    def extract_batch(batch: list) -> None:
        """Extract facts for ``batch`` (uncached, distinct cache keys)."""
        if workers > 1 and len(batch) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(batch)),
                                    thread_name_prefix="rag-facts") as pool:
                futures = [(unit, pool.submit(extract_facts, pipeline, unit, grade=spec.grade,
                                              subject=spec.subject, cache=None,
                                              use_sentence_ids=use_sentence_ids))
                           for unit in batch]
                try:
                    results = [(unit, future.result()) for unit, future in futures]
                except BaseException:
                    for _, future in futures:
                        future.cancel()
                    raise
        else:
            results = [(unit, extract_facts(pipeline, unit, grade=spec.grade, subject=spec.subject,
                                            cache=None, use_sentence_ids=use_sentence_ids))
                       for unit in batch]
        for unit, extracted in results:
            key = cache_key(unit, use_sentence_ids=use_sentence_ids)
            if fact_cache is not None and extracted["error_code"] is None:
                fact_cache[key] = list(extracted["facts"])
            for same in units_by_key[key]:
                facts_by_ku[same.id] = list(extracted["facts"])
                if extracted["error_code"]:
                    fact_errors[same.id] = extracted["error_code"]

    # Units each matrix row may draw from (same rule as fill_blueprint).
    row_units: dict[int, list] = {}
    units_by_key: dict[str, list] = {}
    for row_index, row in enumerate(spec.matrix):
        if matched_units_by_row is not None and row_index in matched_units_by_row:
            pool_units = [u for u in matched_units_by_row[row_index] if in_scope(u, spec.scope)]
        else:
            pool_units = [u for u in units if section_matches(u, row.section)]
        row_units[row_index] = [u for u in pool_units if not u.exercise]
        for unit in row_units[row_index]:
            group = units_by_key.setdefault(cache_key(unit, use_sentence_ids=use_sentence_ids), [])
            if all(other.id != unit.id for other in group):
                group.append(unit)
    cached_units = 0
    for key, group in units_by_key.items():
        if fact_cache is not None and key in fact_cache:
            cached_units += len(group)
            for unit in group:
                facts_by_ku[unit.id] = list(fact_cache[key])
    # Cached units are free: they count toward each row's first batch.
    pending = {i: rank_units_for_facts([u for u in rows if u.id not in facts_by_ku], focus_topic=focus_topic)
               for i, rows in row_units.items()}
    first_budget = {
        i: max(spec.matrix[i].count * FACT_BATCH_PER_ITEM, FACT_BATCH_MIN)
        - sum(1 for u in rows if facts_by_ku.get(u.id))
        for i, rows in row_units.items()
    }
    extracted_units, rounds = 0, 0
    while True:
        plan = fill_blueprint(spec, units, facts_by_ku, seed=seed, matched_units_by_row=matched_units_by_row,
                              allow_fact_reuse=allow_fact_reuse, focus_topic=focus_topic)
        short_rows = sorted({s["row_index"] for s in plan["shortages"]})
        batch, scheduled = [], set()
        for row_index in short_rows:
            row = spec.matrix[row_index]
            size = max(row.count * FACT_BATCH_PER_ITEM, FACT_BATCH_MIN)
            budget = first_budget.pop(row_index, size)
            if budget <= 0:
                budget = size
            queue = pending[row_index]
            while queue and budget > 0:
                unit = queue.pop(0)
                key = cache_key(unit, use_sentence_ids=use_sentence_ids)
                if unit.id in facts_by_ku or key in scheduled:
                    continue
                scheduled.add(key)
                batch.append(unit)
                budget -= 1
        if not batch:
            break
        extract_batch(batch)
        extracted_units += len(batch)
        rounds += 1
    if progress:
        progress({"kind": "facts_ready", "units": len(units), "facts": sum(map(len, facts_by_ku.values())),
                  "extracted_units": extracted_units})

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
                use_sentence_ids=use_sentence_ids, focus_topic=focus_topic,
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
                use_sentence_ids=use_sentence_ids, focus_topic=focus_topic,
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
            "fact_extraction": {"cached_units": cached_units, "extracted_units": extracted_units,
                                "rounds": rounds},
            "units": [u.summary() for u in units]}


def regenerate(pipeline, spec: QuizSpec, draft: dict, unit, facts, *, verify: str = "full",
               use_sentence_ids: bool = False, focus_topic: str | None = None) -> dict:
    """Teacher asked to regenerate one item: new seed, P1 priority, same slot."""
    if draft["status"] != review.REGENERATE:
        raise ValueError("draft_not_marked_for_regeneration")
    count = draft.get("regenerations", 0) + 1
    if focus_topic is None:
        focus_topic = spec.focus_topic
    slot = {"slot_id": draft["slot_id"], "type": draft["type"], "level": draft["level"],
            "fact_ids": draft["fact_ids"], "seed": derive_seed(draft["seed"], "regenerate", count)}
    fresh = generate_item(pipeline, spec, slot, unit, facts, job_id=draft["job_id"], verify=verify,
                          priority=P1_TEACHER, use_sentence_ids=use_sentence_ids, focus_topic=focus_topic)
    return {**fresh, "regenerations": count, "previous_seed": draft["seed"]}
