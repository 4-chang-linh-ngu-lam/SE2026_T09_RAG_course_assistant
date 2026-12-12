import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID, uuid4

from rag.citations.source_quotes import SourceBoundSchemaError, source_quote_enums
from rag.generation.contracts.errors import ContractError, GenerationUnavailable
from rag.generation.contracts.evidence import slice_record
from rag.generation.runtime.scheduler import P1_TEACHER, SchedulerBusy
from rag.generation.tasks.quiz import job as rag_job
from rag.generation.tasks.quiz import review
from rag.generation.tasks.quiz.assemble import item_text
from rag.generation.tasks.quiz.blueprint import (
    MAX_ITEMS_PER_JOB,
    MatrixRow,
    QuizSpec,
    in_scope,
    parse_quiz_spec,
    propose_matrix,
)
from rag.generation.tasks.quiz.facts import cache_key as fact_cache_key
from rag.generation.tasks.quiz.facts import extract_facts
from rag.generation.tasks.quiz.job import is_content_rich, rank_units_for_facts, run_job
from rag.generation.tasks.quiz.knowledge_units import (
    KnowledgeUnit,
    build_knowledge_units,
    is_exercise_record,
    resolve_topic_units,
    section_matches,
)
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.common.class_access import require_active_teacher
from app.common.db import Database
from app.common.errors import AppError
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import ActiveGrant, DocumentPort, GrantSnapshot
from app.integrations.learning_client import LearningPort, QuizExportReceipt
from app.modules.indexing.corpora import active_corpora
from app.modules.quiz.models import DraftStatus, JobStatus, QuizItemDraft, QuizJob
from app.modules.tutor.canonical_fallback import ensure_canonical_cache
from app.runtime.executor import operation_heartbeat
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime

_CANONICAL_UNIT_MAX_TOKENS = 450
_MAX_PROPOSAL_UNITS = 8
_REVIEWED_OR_EXPORTED = frozenset(
    {
        DraftStatus.ACCEPTED,
        DraftStatus.EDITED_ACCEPTED,
        DraftStatus.EXPORT_PENDING,
        DraftStatus.EXPORTED,
        DraftStatus.REJECTED,
        DraftStatus.BLOCKED,
    }
)


class _QuizJobFailure(Exception):
    def __init__(self, error_code: str, *, clear_unreviewed_drafts: bool = False):
        super().__init__(error_code)
        self.error_code = error_code
        self.clear_unreviewed_drafts = clear_unreviewed_drafts


def _token_counter(runtime: RagRuntime):
    try:
        pipeline = runtime.pipeline()
    except AppError:
        pipeline = None
    generator = getattr(pipeline, "generator", None)
    counter = getattr(generator, "counter", None)
    if counter is not None and callable(getattr(counter, "count", None)):
        return counter.count
    return lambda text: max(1, (len(text) + 1) // 2) if text else 0


def _is_external_inference(pipeline) -> bool:
    generator = getattr(pipeline, "generator", None)
    identity = getattr(generator, "identity", None)
    return isinstance(identity, dict) and bool(identity.get("external_inference"))


def _scoped_grants(scope: GrantSnapshot, spec: QuizSpec) -> GrantSnapshot:
    versions = {entry["document_version_id"] for entry in spec.scope}
    allowed = {str(grant.document_version_id) for grant in scope.grants}
    if not versions <= allowed:
        raise AppError(403)
    return scope.model_copy(
        update={
            "grants": tuple(
                grant for grant in scope.grants if str(grant.document_version_id) in versions
            )
        }
    )


def _quotable_record(record: dict) -> dict | None:
    text = record.get("text")
    if not isinstance(text, str) or len(text.strip()) < 40:
        return None
    candidates = [record]
    for cap in (850, 650, 450):
        if len(text) > cap:
            try:
                candidates.append(slice_record(record, 0, cap))
            except ValueError:
                continue
    for candidate in candidates:
        item = {"id": "S1", "text": candidate["text"], "title": "", "record": candidate}
        try:
            enums = source_quote_enums([item])
        except (SourceBoundSchemaError, ValueError):
            continue
        if enums.get("S1"):
            return candidate
    return None


def _fact_key(unit: KnowledgeUnit, *, use_sentence_ids: bool) -> str:
    if use_sentence_ids:
        try:
            return fact_cache_key(unit, use_sentence_ids=True)
        except TypeError:
            pass
    return fact_cache_key(unit)


def _is_quotable_unit(unit: KnowledgeUnit) -> bool:
    try:
        enums = source_quote_enums([unit.evidence()])
    except (SourceBoundSchemaError, ValueError):
        return False
    return bool(enums.get("S1"))


def _ensure_quotable_units(
    grant: ActiveGrant, raw_units: list[KnowledgeUnit], count_tokens
) -> list[KnowledgeUnit]:
    verified: list[KnowledgeUnit] = []
    for unit in raw_units:
        if _is_quotable_unit(unit):
            verified.append(unit)
            continue
        split_ok = False
        for cap in (225, 128, 64):
            try:
                smaller = build_knowledge_units(
                    [unit.record],
                    count_tokens=count_tokens,
                    max_tokens=cap,
                    document_version_of=lambda _record, version=str(grant.document_version_id): version,
                    is_exercise=lambda _record, ex=unit.exercise: ex,
                )
            except ValueError:
                continue
            quotable_parts = [sub for sub in smaller if _is_quotable_unit(sub)]
            if quotable_parts:
                verified.extend(quotable_parts)
                split_ok = True
                break
        if not split_ok and (fitted := _quotable_record(unit.record)) is not None:
            for sub in build_knowledge_units(
                [fitted],
                count_tokens=count_tokens,
                max_tokens=_CANONICAL_UNIT_MAX_TOKENS,
                document_version_of=lambda _record, version=str(grant.document_version_id): version,
                is_exercise=lambda _record, ex=unit.exercise: ex,
            ):
                if _is_quotable_unit(sub):
                    verified.append(sub)
    return verified


def _build_source_units(
    grant: ActiveGrant, records: list[dict], count_tokens
) -> list[KnowledgeUnit]:
    if not records:
        return []
    raw_units = build_knowledge_units(
        records,
        count_tokens=count_tokens,
        max_tokens=_CANONICAL_UNIT_MAX_TOKENS,
        document_version_of=lambda _record, version=str(grant.document_version_id): version,
        is_exercise=is_exercise_record,
    )
    if (
        raw_units
        and all(u.exercise for u in raw_units)
        and any(r.get("unit_kind") not in {"exercise", "activity"} for r in records)
    ):
        raw_units = build_knowledge_units(
            records,
            count_tokens=count_tokens,
            max_tokens=_CANONICAL_UNIT_MAX_TOKENS,
            document_version_of=lambda _record, version=str(grant.document_version_id): version,
            is_exercise=lambda record: record.get("unit_kind") in {"exercise", "activity"},
        )
    return _ensure_quotable_units(grant, raw_units, count_tokens)


def _canonical_quiz_units(
    grant: ActiveGrant, records: list[dict], count_tokens
) -> list[KnowledgeUnit]:
    quotable = [
        {
            **fitted,
            "section_path": fitted.get("section_path") or ["Nội dung tài liệu"],
            "source_quality_warnings": fitted.get("quality_warnings", []),
        }
        for record in records
        if (fitted := _quotable_record(record)) is not None
    ]
    return _build_source_units(grant, quotable, count_tokens)


def _select_proposal_units(
    scoped: list[KnowledgeUnit], total: int, focus_topic: str | None = None
) -> list[KnowledgeUnit]:
    """Select content-rich, evenly distributed units to bound proposal latency.

    With a focus topic, units that mention it are taken first.
    """
    cap = max(4, min(len(scoped), max(total * 2, 4), _MAX_PROPOSAL_UNITS))
    if len(scoped) <= cap:
        return list(scoped)
    rich = [unit for unit in scoped if is_content_rich(unit)]
    pool = rich if len(rich) >= min(cap, 2) else scoped
    if len(pool) <= cap:
        return list(pool)
    if focus_topic:
        keep = {unit.id for unit in rank_units_for_facts(pool, focus_topic=focus_topic)[:cap]}
        return [unit for unit in pool if unit.id in keep]
    step = (len(pool) - 1) / (cap - 1)
    indices = sorted({round(i * step) for i in range(cap)})
    return [pool[i] for i in indices]


def load_quiz_units(
    database: Database,
    runtime: RagRuntime,
    scope: GrantSnapshot,
    spec: QuizSpec,
    canonical_records: dict[UUID, list[dict]] | None = None,
) -> list[KnowledgeUnit]:
    scoped = _scoped_grants(scope, spec)
    count_tokens = _token_counter(runtime)
    units: list[KnowledgeUnit] = []
    indexed_sources: set[str] = set()
    for grant, retriever in active_corpora(database, runtime, scoped):
        indexed_sources.add(grant.source_id)
        records = [
            {
                **child,
                "section_path": child["section_path"] or ["Nội dung tài liệu"],
                "source_quality_warnings": child.get("quality_warnings", []),
            }
            for child in retriever.children.values()
            if child["retrieval_eligible"]
        ]
        units.extend(_build_source_units(grant, records, count_tokens))
    for grant in scoped.grants:
        if grant.source_id in indexed_sources:
            continue
        cached = (
            canonical_records.get(grant.document_version_id, [])
            if canonical_records is not None
            else runtime.canonical_records(grant.document_version_id)
        )
        if cached:
            units.extend(_canonical_quiz_units(grant, cached, count_tokens))
    usable = [unit for unit in units if not unit.exercise and in_scope(unit, spec.scope)]
    if not usable:
        raise AppError(409)
    return usable


async def _teacher_grants(
    core: CoreClient, document: DocumentPort, user: CurrentUser, class_id: UUID, correlation_id: str
) -> GrantSnapshot:
    access = await require_active_teacher(core, user, class_id, correlation_id)
    return await document.active_grants(
        class_id, access.school_id, correlation_id, owner_user_id=user.id
    )


def _verify_grants_still_current(scoped: list[KnowledgeUnit], current: GrantSnapshot) -> None:
    allowed = {(str(grant.document_version_id), grant.source_id) for grant in current.grants}
    if not {(unit.document_version_id, unit.source_id) for unit in scoped} <= allowed:
        raise AppError(403)


async def propose_quiz(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    spec: QuizSpec,
    total: int,
    correlation_id: str,
) -> list[MatrixRow]:
    if (
        str(class_id) != spec.class_id
        or type(total) is not int
        or not 1 <= total <= MAX_ITEMS_PER_JOB
    ):
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database, runtime, document, scoped_grants, correlation_id
    )

    def generate_proposal():
        scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        selected = _select_proposal_units(scoped, total, spec.focus_topic)
        pipeline = runtime.pipeline()
        use_sentence_ids = (
            runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
        )
        fact_cache = runtime.snapshot_quiz_facts(
            {_fact_key(u, use_sentence_ids=use_sentence_ids) for u in selected}
        )
        results: dict[str, dict] = {}
        total_facts = 0
        units_with_facts = 0
        target_facts = max(total * 3, 6)
        min_units = min(len(selected), max(4, min(total, len(selected))))
        version_by_key = {
            _fact_key(unit, use_sentence_ids=use_sentence_ids): UUID(unit.document_version_id)
            for unit in selected
        }
        slots = getattr(getattr(pipeline, "scheduler", None), "_slots", 1)
        workers = min(slots, 8) if type(slots) is int and slots >= 1 else 1
        idx = 0
        if workers > 1 and min_units > 1:
            initial_batch = selected[:min_units]
            uncached = [
                unit
                for unit in initial_batch
                if _fact_key(unit, use_sentence_ids=use_sentence_ids) not in fact_cache
            ]
            extracted_by_id: dict[str, dict] = {}
            if len(uncached) > 1:
                with ThreadPoolExecutor(
                    max_workers=min(workers, len(uncached)),
                    thread_name_prefix="ai-prop",
                ) as pool:
                    futures = {
                        unit.id: pool.submit(
                            extract_facts,
                            pipeline,
                            unit,
                            grade=spec.grade,
                            subject=spec.subject,
                            cache=None,
                            priority=P1_TEACHER,
                            use_sentence_ids=use_sentence_ids,
                        )
                        for unit in uncached
                    }
                    for unit_id, fut in futures.items():
                        extracted_by_id[unit_id] = fut.result()
            for unit in initial_batch:
                key = _fact_key(unit, use_sentence_ids=use_sentence_ids)
                if unit.id in extracted_by_id:
                    extracted = extracted_by_id[unit.id]
                    if extracted.get("error_code") is None:
                        fact_cache[key] = list(extracted["facts"])
                else:
                    extracted = extract_facts(
                        pipeline,
                        unit,
                        grade=spec.grade,
                        subject=spec.subject,
                        cache=fact_cache,
                        priority=P1_TEACHER,
                        use_sentence_ids=use_sentence_ids,
                    )
                results[unit.id] = extracted
                if extracted["facts"]:
                    total_facts += len(extracted["facts"])
                    units_with_facts += 1
            idx = min_units
        for unit in selected[idx:]:
            if total_facts >= target_facts and units_with_facts >= min_units:
                break
            extracted = extract_facts(
                pipeline,
                unit,
                grade=spec.grade,
                subject=spec.subject,
                cache=fact_cache,
                priority=P1_TEACHER,
                use_sentence_ids=use_sentence_ids,
            )
            results[unit.id] = extracted
            if extracted["facts"]:
                total_facts += len(extracted["facts"])
                units_with_facts += 1
        runtime.update_quiz_facts(fact_cache, version_by_key=version_by_key)
        with database.SessionLocal.begin() as session:
            for result in results.values():
                save_provenance(session, result["provenance"])
        proposal = propose_matrix(
            selected, {unit_id: result["facts"] for unit_id, result in results.items()}, total=total
        )
        if not proposal:
            raise AppError(409)
        return scoped, proposal

    try:
        scoped, proposal = await runtime.executor.run(generate_proposal)
    except (GenerationUnavailable, SchedulerBusy):
        raise AppError(503) from None
    current = await _teacher_grants(core, document, user, class_id, correlation_id)
    _verify_grants_still_current(scoped, current)
    return proposal


async def enqueue_job(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    spec_json: dict,
    correlation_id: str,
) -> UUID:
    try:
        spec = parse_quiz_spec(spec_json)
    except ValueError:
        raise AppError(422) from None
    if str(class_id) != spec.class_id or not spec.matrix:
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    if not {entry["document_version_id"] for entry in spec.scope} <= {
        str(grant.document_version_id) for grant in scope.grants
    }:
        raise AppError(403)

    def persist() -> UUID:
        with database.SessionLocal.begin() as session:
            job = QuizJob(
                school_id=scope.school_id,
                class_id=class_id,
                requested_by=user.id,
                spec_json=spec_json,
                total_items=sum(row.count for row in spec.matrix),
            )
            session.add(job)
            session.flush()
            return job.id

    return await run_in_threadpool(persist)


def _insert_draft_row(session: Session, job_id: UUID, draft: dict) -> None:
    save_provenance(session, draft.get("generation_records", []))
    item_type = draft.get("type") or (
        draft["item"].get("type") if isinstance(draft.get("item"), dict) else None
    )
    session.add(
        QuizItemDraft(
            quiz_job_id=job_id,
            slot_id=draft["slot_id"],
            status=DraftStatus(draft["status"]),
            level=draft["level"],
            item_json=draft["item"],
            seed=draft["seed"],
            slot_meta_json={
                "type": item_type,
                "ku_id": draft.get("ku_id"),
                "fact_ids": list(draft.get("fact_ids") or []),
                "regenerations": int(draft.get("regenerations") or 0),
                "flags": list(draft.get("flags") or []),
                **(
                    {"provenance": draft["provenance"]}
                    if isinstance(draft.get("provenance"), dict)
                    else {}
                ),
            },
        )
    )


async def run_queued_job(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    correlation_id: str,
    *,
    learning_authorized: bool = False,
) -> None:
    """Worker entry point. Only one invocation may claim a queued row."""
    key = (
        QuizJob.id == job_id,
        QuizJob.school_id == user.school_id,
        QuizJob.class_id == class_id,
        QuizJob.requested_by == user.id,
    )

    run_id = uuid4()

    def claim():
        with database.SessionLocal.begin() as session:
            claimed = session.scalar(
                update(QuizJob)
                .where(*key, QuizJob.status == JobStatus.QUEUED)
                .values(status=JobStatus.RUNNING, run_id=run_id, updated_at=datetime.now(UTC))
                .returning(QuizJob)
            )
            if claimed is None:
                return None, {}, []
            existing_rows = session.scalars(
                select(QuizItemDraft).where(QuizItemDraft.quiz_job_id == job_id)
            ).all()
            completed = {
                row.slot_id: {
                    "id": str(row.id),
                    "job_id": str(job_id),
                    "slot_id": row.slot_id,
                    "status": row.status.value,
                    "level": row.level,
                    "item": row.item_json,
                    "seed": row.seed,
                    **(row.slot_meta_json or {}),
                    "generation_records": [],
                }
                for row in existing_rows
            }
            bank_rows = session.execute(
                select(QuizItemDraft.id, QuizItemDraft.item_json)
                .join(QuizJob, QuizJob.id == QuizItemDraft.quiz_job_id)
                .where(
                    QuizJob.school_id == user.school_id,
                    QuizJob.class_id == class_id,
                    QuizJob.id != job_id,
                    or_(
                        QuizItemDraft.status.in_(
                            (
                                DraftStatus.ACCEPTED,
                                DraftStatus.EDITED_ACCEPTED,
                                DraftStatus.EXPORT_PENDING,
                                DraftStatus.EXPORTED,
                            )
                        ),
                        and_(
                            QuizJob.status == JobStatus.COMPLETED,
                            QuizItemDraft.status.in_((DraftStatus.PASSED, DraftStatus.FLAGGED)),
                        ),
                    ),
                )
                .order_by(QuizItemDraft.updated_at.desc())
                .limit(200)
            ).all()
            bank_texts = [
                (str(draft_id), item_text(item_json))
                for draft_id, item_json in bank_rows
                if isinstance(item_json, dict) and item_json.get("type")
            ]
            return claimed, completed, bank_texts

    job, completed, bank_texts = await run_in_threadpool(claim)
    if job is None:
        raise AppError(409)

    def refresh() -> bool:
        with database.SessionLocal.begin() as session:
            return (
                session.scalar(
                    update(QuizJob)
                    .where(*key, QuizJob.status == JobStatus.RUNNING, QuizJob.run_id == run_id)
                    .values(updated_at=datetime.now(UTC))
                    .returning(QuizJob.id)
                )
                is not None
            )

    def progress(event: dict) -> None:
        with database.SessionLocal.begin() as session:
            values: dict = {"updated_at": datetime.now(UTC)}
            if event["kind"] == "facts_ready":
                values["fact_cache"] = job.fact_cache
            elif event["kind"] == "item_done":
                values["completed_items"] = event["done"]
            owned = session.scalar(
                update(QuizJob)
                .where(*key, QuizJob.status == JobStatus.RUNNING, QuizJob.run_id == run_id)
                .values(**values)
                .returning(QuizJob.id)
            )
            if owned is None:
                raise AppError(409)
            if event["kind"] == "item_done":
                draft = event.get("draft")
                if isinstance(draft, dict) and draft.get("slot_id"):
                    existing_id = session.scalar(
                        select(QuizItemDraft.id).where(
                            QuizItemDraft.quiz_job_id == job_id,
                            QuizItemDraft.slot_id == draft["slot_id"],
                        )
                    )
                    if existing_id is None:
                        _insert_draft_row(session, job_id, draft)

    def generate(scope: GrantSnapshot, spec: QuizSpec) -> tuple[list[KnowledgeUnit], dict]:
        try:
            scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        except AppError as exc:
            if exc.status_code == 409:
                raise _QuizJobFailure("NO_USABLE_UNITS") from None
            raise
        matched_units_by_row: dict[int, list[KnowledgeUnit]] = {}
        seen_unit_ids: set[str] = set()
        matrix_units: list[KnowledgeUnit] = []
        for row_index, row in enumerate(spec.matrix):
            exact = [unit for unit in scoped if section_matches(unit, row.section)]
            resolved = (
                exact
                if exact
                else resolve_topic_units(scoped, row.section, allow_broad_fallback=False)
            )
            matched_units_by_row[row_index] = resolved
            for unit in resolved:
                if unit.id not in seen_unit_ids:
                    seen_unit_ids.add(unit.id)
                    matrix_units.append(unit)
        if scoped and not matrix_units:
            raise _QuizJobFailure("NO_USABLE_UNITS")
        pipeline = runtime.pipeline()
        use_sentence_ids = (
            runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
        )
        cached_facts = runtime.snapshot_quiz_facts(
            {_fact_key(u, use_sentence_ids=use_sentence_ids) for u in matrix_units}
        )
        for cache_k, cached_list in cached_facts.items():
            job.fact_cache.setdefault(cache_k, cached_list)
        local_embed = None
        encoder = runtime.try_encoder() if callable(getattr(runtime, "try_encoder", None)) else None
        if encoder is not None and callable(getattr(encoder, "encode", None)):
            def _embed(texts: list[str], _encoder=encoder):
                if not texts:
                    return []
                encoded = _encoder.encode(
                    [t if isinstance(t, str) and t.strip() else "." for t in texts],
                    role="passage",
                )
                vectors = encoded[0] if isinstance(encoded, tuple) else encoded
                return [v.tolist() if hasattr(v, "tolist") else list(v) for v in vectors]

            local_embed = _embed
        run_kwargs: dict = {
            "bank_texts": bank_texts,
            "matched_units_by_row": matched_units_by_row,
            "use_sentence_ids": use_sentence_ids,
            "embed": local_embed,
        }
        if _is_external_inference(pipeline):
            run_kwargs["verify"] = runtime.settings.ai_quiz_external_verify
        result = run_job(
            pipeline,
            spec,
            matrix_units,
            job_id=str(job_id),
            fact_cache=job.fact_cache,
            completed=completed,
            progress=progress,
            **run_kwargs,
        )
        runtime.update_quiz_facts(
            job.fact_cache,
            version_by_key={
                _fact_key(u, use_sentence_ids=use_sentence_ids): UUID(u.document_version_id)
                for u in matrix_units
            },
        )
        return scoped, result

    def finish(
        result: dict | None,
        *,
        error_code: str = "QUIZ_JOB_FAILED",
        requeue: bool = False,
        transient: bool = False,
        clear_unreviewed_drafts: bool = False,
    ) -> None:
        with database.SessionLocal.begin() as session:
            row = session.scalar(select(QuizJob).where(*key).with_for_update())
            if row is None or row.status != JobStatus.RUNNING or row.run_id != run_id:
                if result is None:
                    return
                raise AppError(409)
            row.run_id = None
            if requeue or (transient and row.transient_retries == 0):
                if transient:
                    row.transient_retries += 1
                row.status = JobStatus.QUEUED
                row.error_code = None
                row.updated_at = datetime.now(UTC)
                return
            if result is None:
                if clear_unreviewed_drafts:
                    session.execute(
                        delete(QuizItemDraft).where(
                            QuizItemDraft.quiz_job_id == job_id,
                            QuizItemDraft.status.notin_(tuple(_REVIEWED_OR_EXPORTED)),
                        )
                    )
                    kept_count = len(
                        session.scalars(
                            select(QuizItemDraft.id).where(QuizItemDraft.quiz_job_id == job_id)
                        ).all()
                    )
                    row.completed_items = min(row.total_items, kept_count)
                row.status = JobStatus.FAILED
                row.error_code = error_code
                return
            drafts = result["drafts"]
            if not drafts:
                row.status = JobStatus.FAILED
                row.error_code = "NO_USABLE_UNITS"
                row.completed_items = 0
                row.fact_cache = job.fact_cache
                return
            existing_by_slot = {
                draft_row.slot_id: draft_row
                for draft_row in session.scalars(
                    select(QuizItemDraft).where(QuizItemDraft.quiz_job_id == job_id)
                ).all()
            }
            for draft in drafts:
                existing = existing_by_slot.get(draft["slot_id"])
                if existing is not None:
                    if existing.status in _REVIEWED_OR_EXPORTED:
                        continue
                    existing.status = DraftStatus(draft["status"])
                    meta = dict(existing.slot_meta_json or {})
                    meta["flags"] = list(draft.get("flags") or [])
                    existing.slot_meta_json = meta
                    continue
                _insert_draft_row(session, job_id, draft)
            row.status = JobStatus.COMPLETED
            row.completed_items = len(drafts)
            row.fact_cache = job.fact_cache

    try:
        async with operation_heartbeat(runtime.settings.ai_stale_operation_seconds, refresh):
            scope = (
                await document.active_grants(class_id, user.school_id, correlation_id)
                if learning_authorized and user.school_id is not None
                else await _teacher_grants(core, document, user, class_id, correlation_id)
            )
            spec = parse_quiz_spec(job.spec_json)
            scoped_grants = _scoped_grants(scope, spec)
            canonical_records = await ensure_canonical_cache(
                database, runtime, document, scoped_grants, correlation_id
            )
            scoped, result = await runtime.background_executor.run(generate, scope, spec)
            current = (
                await document.active_grants(class_id, user.school_id, correlation_id)
                if learning_authorized and user.school_id is not None
                else await _teacher_grants(core, document, user, class_id, correlation_id)
            )
        try:
            _verify_grants_still_current(scoped, current)
        except AppError:
            raise _QuizJobFailure("SOURCE_ACCESS_REVOKED", clear_unreviewed_drafts=True) from None
        await run_in_threadpool(finish, result)
    except _QuizJobFailure as exc:
        await run_in_threadpool(
            finish,
            None,
            error_code=exc.error_code,
            clear_unreviewed_drafts=exc.clear_unreviewed_drafts,
        )
        raise AppError(403 if exc.error_code == "SOURCE_ACCESS_REVOKED" else 409) from None
    except asyncio.CancelledError:
        await run_in_threadpool(finish, None, requeue=True)
        raise
    except (GenerationUnavailable, SchedulerBusy):
        await run_in_threadpool(finish, None, transient=True)
        raise AppError(503) from None
    except AppError as exc:
        await run_in_threadpool(
            finish,
            None,
            transient=exc.status_code == 503,
            clear_unreviewed_drafts=exc.status_code in {403, 404},
        )
        raise
    except Exception:
        await run_in_threadpool(finish, None)
        raise


async def list_jobs(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
    *,
    limit: int = 20,
) -> list[QuizJob]:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise AppError(422)
    access = await require_active_teacher(core, user, class_id, correlation_id)

    def read() -> list[QuizJob]:
        with database.SessionLocal() as session:
            return list(
                session.scalars(
                    select(QuizJob)
                    .where(
                        QuizJob.school_id == access.school_id,
                        QuizJob.class_id == class_id,
                    )
                    .order_by(QuizJob.created_at.desc(), QuizJob.id.desc())
                    .limit(limit)
                )
            )

    return await run_in_threadpool(read)


async def get_job(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    correlation_id: str,
) -> QuizJob:
    access = await require_active_teacher(core, user, class_id, correlation_id)

    def read() -> QuizJob:
        with database.SessionLocal() as session:
            job = session.scalar(
                select(QuizJob).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == access.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            return job

    return await run_in_threadpool(read)


async def list_drafts(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    correlation_id: str,
) -> list[dict]:
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def read() -> list[dict]:
        with database.SessionLocal() as session:
            job = session.scalar(
                select(QuizJob.id).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            drafts = session.scalars(
                select(QuizItemDraft)
                .where(
                    QuizItemDraft.quiz_job_id == job_id,
                )
                .order_by(QuizItemDraft.slot_id)
            )
            views = []
            for draft in drafts:
                item = draft.item_json
                try:
                    _verify_item_sources(item, scope)
                except AppError:
                    item = None
                views.append(
                    {
                        "id": draft.id,
                        "slot_id": draft.slot_id,
                        "status": draft.status,
                        "level": draft.level,
                        "item": item,
                        "review_reason": draft.review_reason,
                        "learning_item_id": draft.learning_item_id,
                    }
                )
            return views

    return await run_in_threadpool(read)


def _locked_draft(session: Session, scope: GrantSnapshot, draft_id: UUID) -> QuizItemDraft:
    draft = session.scalar(
        select(QuizItemDraft)
        .join(QuizJob, QuizJob.id == QuizItemDraft.quiz_job_id)
        .where(
            QuizItemDraft.id == draft_id,
            QuizJob.school_id == scope.school_id,
            QuizJob.class_id == scope.class_id,
        )
        .with_for_update(of=QuizItemDraft)
    )
    if draft is None:
        raise AppError(404)
    return draft


def _verify_item_sources(item: dict | None, scope: GrantSnapshot) -> None:
    if item is None:
        return
    evidence = list(item.get("evidence", []))
    for statement in item.get("statements", []):
        evidence.extend(statement.get("evidence", []))
    source_ids = scope.source_ids
    if not evidence or any(cite.get("source_id") not in source_ids for cite in evidence):
        raise AppError(403)


def _preserve_original_sources(original: dict, edited: dict) -> dict:
    # The editor owns the updated wording. Citation linkage remains server-controlled.
    result = {key: value for key, value in edited.items() if key != "evidence"}
    if "statements" in original:
        result["statements"] = [
            {"text": new["text"], "truth": new["truth"], "evidence": old["evidence"]}
            for old, new in zip(original["statements"], result["statements"], strict=True)
        ]
    else:
        result["evidence"] = original["evidence"]
    return result


async def review_draft(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    draft_id: UUID,
    decision: str,
    correlation_id: str,
    *,
    reason: str | None = None,
    edited_item: dict | None = None,
) -> DraftStatus:
    if reason is not None and reason not in review.REJECT_REASONS:
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def persist() -> DraftStatus:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, scope, draft_id)
            job = session.get(QuizJob, draft.quiz_job_id)
            if job is None:
                raise AppError(404)
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                raise AppError(409)
            if decision in {"accept", "edit"}:
                _verify_item_sources(draft.item_json, scope)
            try:
                result = review.review(
                    {"status": draft.status, "item": draft.item_json},
                    decision,
                    reviewer_id=str(user.id),
                    reason=reason,
                    edited_item=edited_item,
                )
            except ContractError:
                raise AppError(422) from None
            except (ValueError, KeyError, TypeError):
                raise AppError(409) from None
            draft.status = DraftStatus(result["status"])
            if draft.status == DraftStatus.EDITED_ACCEPTED:
                draft.original_item_json = draft.item_json
                draft.item_json = _preserve_original_sources(
                    draft.original_item_json, result["item"]
                )
            draft.reviewer_id = user.id
            draft.review_reason = result.get("review_reason")
            return draft.status

    return await run_in_threadpool(persist)


async def export_draft(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    class_id: UUID,
    draft_id: UUID,
    correlation_id: str,
) -> QuizExportReceipt:
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def prepare() -> dict | QuizExportReceipt:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, scope, draft_id)
            if draft.status == DraftStatus.EXPORTED:
                return receipt_for(draft)
            if draft.status not in {
                DraftStatus.ACCEPTED,
                DraftStatus.EDITED_ACCEPTED,
                DraftStatus.EXPORT_PENDING,
            }:
                raise AppError(409)
            _verify_item_sources(draft.item_json, scope)
            payload = _export_payload_for_draft(draft, scope)
            draft.status = DraftStatus.EXPORT_PENDING
            return payload

    def receipt_for(draft: QuizItemDraft) -> QuizExportReceipt:
        return QuizExportReceipt(
            class_id=class_id,
            school_id=scope.school_id,
            idempotency_key=draft_id,
            learning_item_id=draft.learning_item_id,
        )

    def handle_permanent_error(status_code: int) -> None:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, scope, draft_id)
            if draft.status != DraftStatus.EXPORT_PENDING:
                return
            if status_code == 403:
                draft.status = DraftStatus.BLOCKED
                draft.review_reason = "source_access_revoked"
            else:
                draft.status = (
                    DraftStatus.EDITED_ACCEPTED
                    if draft.original_item_json
                    else DraftStatus.ACCEPTED
                )

    prepared = await run_in_threadpool(prepare)
    if isinstance(prepared, QuizExportReceipt):
        return prepared
    try:
        receipt = await learning.export_quiz_item(
            class_id, scope.school_id, draft_id, prepared, correlation_id
        )
    except AppError as exc:
        if 400 <= exc.status_code < 500:
            await run_in_threadpool(handle_permanent_error, exc.status_code)
        raise

    def finish() -> None:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, scope, draft_id)
            if draft.status == DraftStatus.EXPORTED and receipt_for(draft) == receipt:
                return
            if draft.status != DraftStatus.EXPORT_PENDING:
                raise AppError(409)
            draft.status = DraftStatus.EXPORTED
            draft.learning_item_id = receipt.learning_item_id

    await run_in_threadpool(finish)
    return receipt


def _draft_view(draft: QuizItemDraft, scope: GrantSnapshot) -> dict:
    item = draft.item_json
    try:
        _verify_item_sources(item, scope)
    except AppError:
        item = None
    return {
        "id": draft.id,
        "slot_id": draft.slot_id,
        "status": draft.status,
        "level": draft.level,
        "item": item,
        "review_reason": draft.review_reason,
        "learning_item_id": draft.learning_item_id,
    }


async def regenerate_draft(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    draft_id: UUID,
    correlation_id: str,
) -> dict:
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def load_target() -> dict:
        with database.SessionLocal() as session:
            draft = _locked_draft(session, scope, draft_id)
            if draft.status != DraftStatus.REGENERATE:
                raise AppError(409)
            job = session.get(QuizJob, draft.quiz_job_id)
            if job is None:
                raise AppError(404)
            return {
                "job_id": job.id,
                "spec_json": dict(job.spec_json),
                "fact_cache": dict(job.fact_cache or {}),
                "slot_id": draft.slot_id,
                "level": draft.level,
                "seed": draft.seed,
                "item_json": draft.item_json,
                "slot_meta_json": dict(draft.slot_meta_json or {}),
            }

    target = await run_in_threadpool(load_target)
    try:
        spec = parse_quiz_spec(target["spec_json"])
    except ValueError:
        raise AppError(422) from None
    meta = target["slot_meta_json"]
    item_type = (
        meta.get("type")
        or (target["item_json"].get("type") if isinstance(target["item_json"], dict) else None)
        or (spec.matrix[0].type if spec.matrix else "single_choice")
    )

    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database, runtime, document, scoped_grants, correlation_id
    )

    def run_regenerate():
        scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        unit = next((u for u in scoped if u.id == meta.get("ku_id")), None)
        if unit is None:
            slot_match = re.fullmatch(r"r(\d+)-\d+", target["slot_id"])
            if slot_match is not None:
                row_idx = int(slot_match.group(1))
                if 0 <= row_idx < len(spec.matrix):
                    row_section = spec.matrix[row_idx].section
                    unit = next((u for u in scoped if section_matches(u, row_section)), None)
        if unit is None:
            raise AppError(409)
        pipeline = runtime.pipeline()
        use_sentence_ids = (
            runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
        )
        fact_cache = runtime.snapshot_quiz_facts(
            {_fact_key(unit, use_sentence_ids=use_sentence_ids)}
        )
        fact_cache.update(target["fact_cache"])
        extracted = extract_facts(
            pipeline,
            unit,
            grade=spec.grade,
            subject=spec.subject,
            cache=fact_cache,
            priority=P1_TEACHER,
            use_sentence_ids=use_sentence_ids,
        )
        runtime.update_quiz_facts(
            fact_cache,
            version_by_key={
                _fact_key(unit, use_sentence_ids=use_sentence_ids): UUID(unit.document_version_id)
            },
        )
        all_facts = extracted["facts"]
        wanted_ids = set(meta.get("fact_ids") or [])
        facts = [f for f in all_facts if f.get("id") in wanted_ids] or list(all_facts)
        draft_dict = {
            "id": str(draft_id),
            "job_id": str(target["job_id"]),
            "slot_id": target["slot_id"],
            "type": item_type,
            "level": target["level"],
            "ku_id": unit.id,
            "fact_ids": [f["id"] for f in facts if isinstance(f, dict) and f.get("id")],
            "seed": target["seed"] if target["seed"] is not None else 0,
            "status": review.REGENERATE,
            "regenerations": int(meta.get("regenerations") or 0),
        }
        if _is_external_inference(pipeline):
            fresh = rag_job.regenerate(
                pipeline,
                spec,
                draft_dict,
                unit,
                facts,
                verify=runtime.settings.ai_quiz_external_verify,
                use_sentence_ids=use_sentence_ids,
            )
        else:
            fresh = rag_job.regenerate(pipeline, spec, draft_dict, unit, facts)
        return scoped, fresh, fact_cache, extracted.get("provenance", []), unit.id

    try:
        scoped, fresh, fact_cache, fact_provenance, unit_id = await runtime.executor.run(
            run_regenerate
        )
    except (GenerationUnavailable, SchedulerBusy):
        raise AppError(503) from None

    current = await _teacher_grants(core, document, user, class_id, correlation_id)
    _verify_grants_still_current(scoped, current)

    def persist() -> dict:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, current, draft_id)
            if draft.status != DraftStatus.REGENERATE:
                raise AppError(409)
            job = session.get(QuizJob, draft.quiz_job_id)
            save_provenance(session, [*fact_provenance, *fresh.get("generation_records", [])])
            draft.status = DraftStatus(fresh["status"])
            draft.item_json = fresh["item"]
            draft.original_item_json = None
            draft.seed = fresh["seed"]
            draft.reviewer_id = None
            draft.review_reason = None
            draft.slot_meta_json = {
                "type": fresh.get("type") or item_type,
                "ku_id": unit_id,
                "fact_ids": list(fresh.get("fact_ids") or []),
                "regenerations": int(fresh.get("regenerations") or 0),
                "flags": list(fresh.get("flags") or []),
                **(
                    {"provenance": fresh["provenance"]}
                    if isinstance(fresh.get("provenance"), dict)
                    else {}
                ),
            }
            if job is not None:
                job.fact_cache = fact_cache
            return _draft_view(draft, current)

    return await run_in_threadpool(persist)


def _export_payload_for_draft(draft: QuizItemDraft, scope: GrantSnapshot) -> dict:
    approved_status = review.EDITED_ACCEPTED if draft.original_item_json else review.ACCEPTED
    meta = draft.slot_meta_json if isinstance(draft.slot_meta_json, dict) else {}
    provenance = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else {}
    payload = review.export_payload(
        {
            "id": str(draft.id),
            "item": draft.item_json,
            "status": approved_status,
            "level": draft.level,
            "seed": draft.seed,
            "provenance": provenance,
        },
        job={"id": str(draft.quiz_job_id)},
        approved_by=str(draft.reviewer_id),
    )
    # Learning also accepts imports when its Document adapter is offline. Preserve
    # the private scope so student projections can still hide the reference.
    private = {g.source_id: g for g in scope.grants if g.access_scope == "TEACHER_LIBRARY"}
    for source in payload["sources"]:
        if grant := private.get(source["source_id"]):
            source.update(
                document_id=str(grant.document_id),
                document_version_id=str(grant.document_version_id),
                access_scope=grant.access_scope,
            )
    if "statements" in payload["item"]:
        payload["item"]["statements"] = [
            {key: value for key, value in statement.items() if key != "evidence"}
            for statement in payload["item"]["statements"]
        ]
    return payload


def _prepare_export_or_block(
    database: Database, scope: GrantSnapshot, draft_id: UUID
) -> tuple[str, dict | None]:
    with database.SessionLocal.begin() as session:
        draft = _locked_draft(session, scope, draft_id)
        if draft.status != DraftStatus.EXPORT_PENDING:
            return "skip", None
        try:
            _verify_item_sources(draft.item_json, scope)
        except AppError:
            draft.status = DraftStatus.BLOCKED
            draft.review_reason = "source_access_revoked"
            return "blocked", None
        return "ready", _export_payload_for_draft(draft, scope)


def _mark_draft_blocked(
    database: Database, scope: GrantSnapshot, draft_id: UUID, reason: str
) -> bool:
    with database.SessionLocal.begin() as session:
        draft = _locked_draft(session, scope, draft_id)
        if draft.status != DraftStatus.EXPORT_PENDING:
            return False
        draft.status = DraftStatus.BLOCKED
        draft.review_reason = reason
        return True


def _mark_draft_exported(
    database: Database, scope: GrantSnapshot, draft_id: UUID, receipt: QuizExportReceipt
) -> bool:
    with database.SessionLocal.begin() as session:
        draft = _locked_draft(session, scope, draft_id)
        if draft.status != DraftStatus.EXPORT_PENDING:
            return False
        draft.status = DraftStatus.EXPORTED
        draft.learning_item_id = receipt.learning_item_id
        return True


async def retry_pending_exports(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    correlation_id: str,
    *,
    limit: int = 20,
) -> dict[str, int]:
    def list_pending() -> list[tuple[UUID, UUID, UUID, UUID]]:
        with database.SessionLocal.begin() as session:
            rows = session.execute(
                select(
                    QuizItemDraft.id,
                    QuizJob.class_id,
                    QuizJob.school_id,
                    QuizItemDraft.reviewer_id,
                )
                .join(QuizJob, QuizJob.id == QuizItemDraft.quiz_job_id)
                .where(QuizItemDraft.status == DraftStatus.EXPORT_PENDING)
                .order_by(QuizItemDraft.updated_at, QuizItemDraft.id)
                .limit(limit)
                .with_for_update(of=QuizItemDraft, skip_locked=True)
            ).all()
            if rows:
                # Move this batch behind untouched drafts, including when a dependency stays down.
                session.execute(
                    update(QuizItemDraft)
                    .where(QuizItemDraft.id.in_([row.id for row in rows]))
                    .values(updated_at=datetime.now(UTC))
                )
            return [tuple(row) for row in rows]

    pending = await run_in_threadpool(list_pending)
    sent = blocked = failed = 0

    for draft_id, class_id, school_id, owner_id in pending:
        teacher = CurrentUser(
            id=owner_id, school_id=school_id, roles=("LECTURER",), status="ACTIVE"
        )
        try:
            scope = await _teacher_grants(core, document, teacher, class_id, correlation_id)
        except AppError as exc:
            if exc.status_code in (403, 404):
                empty_scope = GrantSnapshot(class_id=class_id, school_id=school_id, grants=())
                if await run_in_threadpool(
                    _mark_draft_blocked, database, empty_scope, draft_id, "teacher_access_revoked"
                ):
                    blocked += 1
            else:
                failed += 1
            continue

        state, payload = await run_in_threadpool(
            _prepare_export_or_block, database, scope, draft_id
        )
        if state == "skip":
            continue
        if state == "blocked":
            blocked += 1
            continue
        try:
            receipt = await learning.export_quiz_item(
                class_id, school_id, draft_id, payload, correlation_id
            )
        except AppError as exc:
            if 400 <= exc.status_code < 500:
                reason = "source_access_revoked" if exc.status_code == 403 else "export_rejected"
                if await run_in_threadpool(_mark_draft_blocked, database, scope, draft_id, reason):
                    blocked += 1
            else:
                failed += 1
            continue

        if await run_in_threadpool(_mark_draft_exported, database, scope, draft_id, receipt):
            sent += 1

    return {"exports_sent": sent, "exports_blocked": blocked, "exports_failed": failed}
