import asyncio
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from rag.citations.evidence_sanitizer import quarantine_suspicious_evidence
from rag.citations.source_quotes import SourceBoundSchemaError, source_quote_enums
from rag.generation.contracts.errors import ContractError, GenerationUnavailable
from rag.generation.contracts.evidence import slice_record
from rag.generation.pipeline import GenerationCancelled
from rag.generation.runtime.deadline import DeadlineExceeded, deadline_scope
from rag.generation.runtime.scheduler import P1_TEACHER, SchedulerBusy
from rag.generation.tasks.quiz import job as rag_job
from rag.generation.tasks.quiz import review
from rag.generation.tasks.quiz.assemble import item_text
from rag.generation.tasks.quiz.blueprint import (
    MAX_ITEMS_PER_JOB,
    MatrixRow,
    QuizSpec,
    in_scope,
    parse_instruction,
    parse_quiz_spec,
    propose_matrix,
)
from rag.generation.tasks.quiz.facts import VERSION as FACT_EXTRACT_VERSION
from rag.generation.tasks.quiz.facts import cache_key as fact_cache_key
from rag.generation.tasks.quiz.facts import extract_facts
from rag.generation.tasks.quiz.job import is_content_rich, rank_units_for_facts, run_job
from rag.generation.tasks.quiz.knowledge_units import (
    KnowledgeUnit,
    build_knowledge_units,
    exercise_owner_label,
    is_exercise_record,
    resolve_exercise_units,
    resolve_topic_units,
    section_matches,
)
from rag.generation.tasks.quiz.preflight import analyze_coverage
from rag.generation.tasks.quiz.presets import THPT_PRESETS, default_section_key
from rag.indexing.canonical_text import locate_spans_in_page_ranges
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

import app.modules.indexing.corpora as corpora_mod
from app.common.class_access import require_active_teacher
from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import ActiveGrant, DocumentPort, GrantSnapshot
from app.integrations.learning_client import (
    BankCoverageResponse,
    ExamPaperImportReceipt,
    LearningPort,
    QuizExportReceipt,
)
from app.modules.indexing.corpora import active_corpora, active_indexed_children
from app.modules.quiz.models import (
    DraftStatus,
    JobStatus,
    QuizItemDraft,
    QuizJob,
    QuizUnitFactCache,
)
from app.modules.tutor.canonical_fallback import (
    ensure_canonical_cache,
    ensure_page_figures,
    figures_for_spans,
)
from app.runtime.executor import cancel_when_released, operation_heartbeat
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime, trim_process_memory

_DEFAULT_ACTIVE_CORPORA = active_corpora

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


_FACT_LEVELS = ("biet", "hieu", "van_dung")
_FACT_CACHE_IN_CHUNK = 500
_JOB_MODES = frozenset({"QUICK_QUIZ", "THPT_EXAM"})
_SLOT_ROW_RE = re.compile(r"r(\d+)-\d+")
# Upper bound on how long a running job keeps calling the model after it was
# cancelled from another process (see cancel_when_released).
_CANCEL_POLL_MAX_SECONDS = 5.0


def _cancel_poll_seconds(runtime: RagRuntime) -> float:
    configured = float(getattr(runtime.settings, "ai_worker_poll_seconds", 2.0))
    return max(0.01, min(configured, _CANCEL_POLL_MAX_SECONDS))


def _suspicious_empty_facts(unit: KnowledgeUnit, facts: object) -> bool:
    """True for an empty extraction of a prose-sized unit.

    Short and table-of-contents units legitimately yield no facts, so caching that
    result across jobs saves model calls. A content-rich unit without a single
    fact is more likely one weak model answer; sharing it would hide the unit from
    every later job, so it stays in the job's own cache only.
    """
    return isinstance(facts, list) and not facts and is_content_rich(unit)


def _load_persistent_fact_cache(session: Session, cache_keys: set[str]) -> dict[str, list[dict]]:
    """Facts stored by earlier jobs (any process) for these cache keys."""
    keys = sorted(key for key in cache_keys if isinstance(key, str) and 0 < len(key) <= 255)
    loaded: dict[str, list[dict]] = {}
    for start in range(0, len(keys), _FACT_CACHE_IN_CHUNK):
        chunk = keys[start : start + _FACT_CACHE_IN_CHUNK]
        rows = session.execute(
            select(QuizUnitFactCache.cache_key, QuizUnitFactCache.facts_json).where(
                QuizUnitFactCache.cache_key.in_(chunk)
            )
        ).all()
        for key, facts in rows:
            if isinstance(facts, list):
                loaded[key] = list(facts)
    return loaded


def _fact_level_counts(facts: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {level: 0 for level in _FACT_LEVELS}
    for fact in facts:
        level = fact.get("level_hint") if isinstance(fact, dict) else None
        if level in counts:
            counts[level] += 1
    return counts


def _extractor_version(key: str, facts: list[dict]) -> str:
    first = facts[0] if facts and isinstance(facts[0], dict) else {}
    version = first.get("task_version")
    if not isinstance(version, str) or not version:
        # Units without facts still record which extractor produced the empty result.
        prefix, sep, _ = key.partition(":")
        version = prefix if sep and prefix else FACT_EXTRACT_VERSION
    return version[:64]


def _upsert_persistent_fact_cache(
    session: Session,
    units_by_key: dict[str, KnowledgeUnit],
    fact_cache: dict[str, list[dict]],
    *,
    use_sentence_ids: bool,
) -> int:
    """Store extracted facts portably (select, then insert or update). Returns rows written."""
    pending: dict[str, tuple[KnowledgeUnit, UUID, list[dict]]] = {}
    for key, unit in units_by_key.items():
        facts = fact_cache.get(key)
        if not isinstance(facts, list) or len(key) > 255 or len(unit.id) > 128:
            continue
        if _suspicious_empty_facts(unit, facts):
            continue
        # Never file facts under a key that does not belong to this unit.
        if _fact_key(unit, use_sentence_ids=use_sentence_ids) != key:
            continue
        try:
            version_id = UUID(str(unit.document_version_id))
        except ValueError:
            continue
        pending[key] = (unit, version_id, list(facts))
    if not pending:
        return 0
    existing: dict[str, QuizUnitFactCache] = {}
    keys = sorted(pending)
    for start in range(0, len(keys), _FACT_CACHE_IN_CHUNK):
        chunk = keys[start : start + _FACT_CACHE_IN_CHUNK]
        for row in session.scalars(
            select(QuizUnitFactCache).where(QuizUnitFactCache.cache_key.in_(chunk))
        ):
            existing[row.cache_key] = row
    written = 0
    for key in keys:
        unit, version_id, facts = pending[key]
        values = {
            "document_version_id": version_id,
            "ku_id": unit.id,
            "extractor_version": _extractor_version(key, facts),
            "is_exercise": bool(unit.exercise),
            "section_path_json": [str(part) for part in unit.section_path],
            "facts_json": facts,
            "level_counts_json": _fact_level_counts(facts),
        }
        row = existing.get(key)
        if row is None:
            session.add(QuizUnitFactCache(cache_key=key, **values))
            written += 1
        elif any(getattr(row, name) != value for name, value in values.items()):
            for name, value in values.items():
                setattr(row, name, value)
            row.updated_at = datetime.now(UTC)
            written += 1
    session.flush()
    return written


def _read_fact_cache(database: Database, keys: set[str]) -> dict[str, list[dict]]:
    if not keys:
        return {}
    with database.SessionLocal() as session:
        return _load_persistent_fact_cache(session, keys)


def _cached_facts_for(
    database: Database,
    runtime: RagRuntime,
    units: list[KnowledgeUnit],
    *,
    use_sentence_ids: bool,
) -> dict[str, list[dict]]:
    """Persistent cache merged with this process's cache (the latter wins).

    Empty results of content-rich units (including rows stored before that rule)
    count as a miss, so the unit is extracted again.
    """
    keyed = {_fact_key(unit, use_sentence_ids=use_sentence_ids): unit for unit in units}
    merged = _read_fact_cache(database, set(keyed))
    merged.update(runtime.snapshot_quiz_facts(set(keyed)))
    return {
        key: facts
        for key, facts in merged.items()
        if key not in keyed or not _suspicious_empty_facts(keyed[key], facts)
    }


def _persist_fact_cache(
    database: Database,
    units: list[KnowledgeUnit],
    fact_cache: dict[str, list[dict]],
    *,
    use_sentence_ids: bool,
) -> int:
    units_by_key: dict[str, KnowledgeUnit] = {}
    for unit in units:
        key = _fact_key(unit, use_sentence_ids=use_sentence_ids)
        if key in fact_cache:
            units_by_key.setdefault(key, unit)
    if not units_by_key:
        return 0
    try:
        with database.SessionLocal.begin() as session:
            return _upsert_persistent_fact_cache(
                session, units_by_key, fact_cache, use_sentence_ids=use_sentence_ids
            )
    except IntegrityError:
        # A concurrent job stored the same unit first; both extracted from identical evidence.
        return 0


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
    grant: ActiveGrant, records: list[dict], count_tokens, *, runtime: RagRuntime | None = None
) -> list[KnowledgeUnit]:
    if not records:
        return []
    safe_records, quarantined = quarantine_suspicious_evidence(records)
    if quarantined:
        runtime_metrics = getattr(runtime, "metrics", None)
        if callable(getattr(runtime_metrics, "record_quarantine", None)):
            for item in quarantined:
                warnings = item.get("source_warnings") or ("indirect_prompt_injection_suspected",)
                for warning in warnings:
                    runtime_metrics.record_quarantine("quiz", str(warning))
        logger.warning("quiz_evidence_quarantined count=%s", len(quarantined))
    if not safe_records:
        return []
    raw_units = build_knowledge_units(
        safe_records,
        count_tokens=count_tokens,
        max_tokens=_CANONICAL_UNIT_MAX_TOKENS,
        document_version_of=lambda _record, version=str(grant.document_version_id): version,
        is_exercise=is_exercise_record,
    )
    if (
        raw_units
        and all(u.exercise for u in raw_units)
        and any(r.get("unit_kind") not in {"exercise", "activity"} for r in safe_records)
    ):
        raw_units = build_knowledge_units(
            safe_records,
            count_tokens=count_tokens,
            max_tokens=_CANONICAL_UNIT_MAX_TOKENS,
            document_version_of=lambda _record, version=str(grant.document_version_id): version,
            is_exercise=lambda record: record.get("unit_kind") in {"exercise", "activity"},
        )
    return _ensure_quotable_units(grant, raw_units, count_tokens)


def _canonical_quiz_units(
    grant: ActiveGrant, records: list[dict], count_tokens, *, runtime: RagRuntime | None = None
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
    return _build_source_units(grant, quotable, count_tokens, runtime=runtime)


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


def _exercise_share(content: str, total: int, has_exercises: bool) -> int:
    """How many of ``total`` proposed items come from exercise templates."""
    if not has_exercises or content == "theory":
        return 0
    if content == "exercise":
        return total
    return total // 2 if total > 1 else 0


def _record_pages(
    record: dict[str, Any], page_ranges: list[dict[str, Any]] | None = None
) -> list[int]:
    """Resolve 1-based page numbers covered by a record or indexed child's spans."""
    pages: list[int] = []
    seen: set[int] = set()

    def _add(page_num: object) -> None:
        if isinstance(page_num, int) and page_num > 0 and page_num not in seen:
            seen.add(page_num)
            pages.append(page_num)

    _add(record.get("page"))
    for span in record.get("source_spans") or ():
        if not isinstance(span, dict):
            continue
        if isinstance(span.get("page"), int):
            _add(span["page"])
            continue
        if not page_ranges:
            continue
        start = span.get("source_start")
        end = span.get("source_end")
        if not (isinstance(start, int) and isinstance(end, int) and start >= 0 and end > start):
            continue
        matched = [
            entry["page"]
            for entry in page_ranges
            if isinstance(entry.get("page"), int)
            and isinstance(entry.get("start"), int)
            and isinstance(entry.get("end"), int)
            and max(entry["start"], start) < min(entry["end"], end)
        ]
        if matched:
            for page_num in matched:
                _add(page_num)
            continue
        loc = locate_spans_in_page_ranges(
            [{"sections": (), **entry} if "sections" not in entry else entry for entry in page_ranges],
            [(start, end)],
        )
        if isinstance(loc, dict):
            _add(loc.get("page"))
    return pages


def _attach_page_figures(
    grant: ActiveGrant,
    record: dict[str, Any],
    figure_index: dict[str, Any] | None,
) -> dict[str, Any]:
    """Attach reference-only figure metadata matching the record's resolved pages."""
    out = dict(record)
    page_ranges = figure_index.get("page_ranges") if isinstance(figure_index, dict) else None
    by_page = figure_index.get("by_page") if isinstance(figure_index, dict) else None
    pages = _record_pages(out, page_ranges if isinstance(page_ranges, list) else None)
    if pages and not isinstance(out.get("page"), int):
        out["page"] = pages[0]
    if out.get("figures") or not isinstance(by_page, dict) or not by_page or not pages:
        return out
    spans = [
        (span["source_start"], span["source_end"])
        for span in out.get("source_spans") or ()
        if isinstance(span, dict)
        and isinstance(span.get("source_start"), int)
        and isinstance(span.get("source_end"), int)
    ]
    attached: list[dict[str, Any]] = []
    seen_figs: set[tuple[str, str]] = set()
    for page_num in pages:
        # Anchored figures first; unpaged (DOCX) figures only when the text anchors them.
        for fig in figures_for_spans(by_page.get(page_num) or (), spans):
            if not isinstance(fig, dict):
                continue
            block_id = fig.get("block_id")
            if not isinstance(block_id, str) or not block_id:
                continue
            version_id = str(fig.get("document_version_id") or grant.document_version_id)
            key = (version_id, block_id)
            if key in seen_figs:
                continue
            seen_figs.add(key)
            ref = dict(fig)
            ref.setdefault("document_id", str(grant.document_id))
            ref.setdefault("document_version_id", str(grant.document_version_id))
            attached.append(ref)
    if attached:
        out["figures"] = attached
    return out


def load_quiz_units(
    database: Database,
    runtime: RagRuntime,
    scope: GrantSnapshot,
    spec: QuizSpec,
    canonical_records: dict[UUID, list[dict]] | None = None,
    page_figures: dict[UUID, dict[str, Any]] | None = None,
) -> list[KnowledgeUnit]:
    scoped = _scoped_grants(scope, spec)
    count_tokens = _token_counter(runtime)
    units: list[KnowledgeUnit] = []
    indexed_sources: set[str] = set()
    resolved_figures = page_figures if page_figures is not None else {}
    if (
        active_corpora is not _DEFAULT_ACTIVE_CORPORA
        or corpora_mod.active_corpora is not _DEFAULT_ACTIVE_CORPORA
    ):
        active_fn = (
            active_corpora
            if active_corpora is not _DEFAULT_ACTIVE_CORPORA
            else corpora_mod.active_corpora
        )
        source_children = (
            (
                grant,
                [
                    child
                    for child in retriever.children.values()
                    if child["retrieval_eligible"]
                ],
            )
            for grant, retriever in active_fn(database, runtime, scoped)
        )
    else:
        source_children = active_indexed_children(database, runtime, scoped)
    for grant, eligible_children in source_children:
        indexed_sources.add(grant.source_id)
        fig_index = resolved_figures.get(grant.document_version_id)
        if fig_index is None and hasattr(runtime, "page_figures"):
            fig_index = runtime.page_figures(
                grant.document_version_id,
                scope.canonical_sha256(grant.document_version_id),
            )
        records = [
            _attach_page_figures(
                grant,
                {
                    **child,
                    "section_path": child["section_path"] or ["Nội dung tài liệu"],
                    "source_quality_warnings": child.get("quality_warnings", []),
                },
                fig_index,
            )
            for child in eligible_children
        ]
        units.extend(_build_source_units(grant, records, count_tokens, runtime=runtime))
    for grant in scoped.grants:
        if grant.source_id in indexed_sources:
            continue
        cached = (
            canonical_records.get(grant.document_version_id, [])
            if canonical_records is not None
            else runtime.canonical_records(grant.document_version_id)
        )
        if cached:
            units.extend(_canonical_quiz_units(grant, cached, count_tokens, runtime=runtime))
    keep_exercises = spec.uses_exercises
    usable = [
        unit
        for unit in units
        if (keep_exercises or not unit.exercise) and in_scope(unit, spec.scope)
    ]
    if not usable:
        raise AppError(409)
    return usable


_GENERIC_SECTION_PLACEHOLDERS = frozenset(
    {
        "",
        "noi dung tai lieu",
        "noi dung trong tam tai lieu",
        "toan bo tai lieu",
        "tat ca",
    }
)


def _is_generic_section(section: object) -> bool:
    from rag.search.retrieval_lexical import accent_fold

    if isinstance(section, (tuple, list)):
        text = " ".join(str(part).strip() for part in section if str(part).strip())
    else:
        text = str(section or "").strip()
    return accent_fold(text) in _GENERIC_SECTION_PLACEHOLDERS


def _match_matrix_rows(
    spec: QuizSpec, scoped: list[KnowledgeUnit]
) -> tuple[dict[int, list[KnowledgeUnit]], list[KnowledgeUnit]]:
    """Units each matrix row may draw from, and their de-duplicated union."""
    matched_units_by_row: dict[int, list[KnowledgeUnit]] = {}
    seen_unit_ids: set[str] = set()
    matrix_units: list[KnowledgeUnit] = []
    for row_index, row in enumerate(spec.matrix):
        if _is_generic_section(row.section):
            if row.source == "exercise":
                resolved = [unit for unit in scoped if unit.exercise]
            else:
                non_ex = [unit for unit in scoped if not unit.exercise]
                named = [
                    unit
                    for unit in non_ex
                    if tuple(unit.section_path) != ("Nội dung tài liệu",)
                ]
                resolved = named if named else non_ex
        elif row.source == "exercise":
            resolved = resolve_exercise_units(scoped, row.section)
        else:
            exact = [
                unit
                for unit in scoped
                if not unit.exercise and section_matches(unit, row.section)
            ]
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
    return matched_units_by_row, matrix_units


async def _teacher_grants(
    core: CoreClient, document: DocumentPort, user: CurrentUser, class_id: UUID, correlation_id: str
) -> GrantSnapshot:
    access = await require_active_teacher(core, user, class_id, correlation_id)
    return await document.active_grants(
        class_id, access.school_id, correlation_id, owner_user_id=user.id
    )


async def list_sources(
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
) -> list[dict]:
    """Return active CLASS_GRANT and owned TEACHER_LIBRARY sources for an active teacher."""
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    doc_name_fn = getattr(document, "document_name", None)
    doc_ver_fn = getattr(document, "document_version_number", None)
    sources: list[dict] = []
    for grant in scope.grants:
        cached_name = doc_name_fn(grant.document_version_id) if callable(doc_name_fn) else None
        cached_ver = doc_ver_fn(grant.document_version_id) if callable(doc_ver_fn) else None
        title = cached_name or f"Tài liệu {str(grant.document_id)[:8]}"
        sources.append(
            {
                "document_id": grant.document_id,
                "document_version_id": grant.document_version_id,
                "source_id": grant.source_id,
                "title": title,
                "version_number": cached_ver or 1,
                "access_scope": grant.access_scope,
            }
        )
    return sources


def _job_scope_version_ids(job: QuizJob) -> set[str]:
    spec = job.spec_json if isinstance(job.spec_json, dict) else {}
    scope_entries = spec.get("scope")
    if not isinstance(scope_entries, list):
        return set()
    versions: set[str] = set()
    for entry in scope_entries:
        if isinstance(entry, dict) and entry.get("document_version_id") is not None:
            versions.add(str(entry["document_version_id"]))
    return versions


def _job_uses_unowned_sources(job: QuizJob, scope: GrantSnapshot) -> bool:
    versions = _job_scope_version_ids(job)
    if not versions:
        return False
    allowed = {str(grant.document_version_id) for grant in scope.grants}
    return not versions <= allowed


def _require_job_access(job: QuizJob, user: CurrentUser, scope: GrantSnapshot | None) -> None:
    """Co-lecturers cannot inspect, cancel, review or export TEACHER_LIBRARY jobs they do not own."""
    if job.requested_by == user.id:
        return
    if scope is None or _job_uses_unowned_sources(job, scope):
        raise AppError(403)


async def _optional_teacher_scope_for_other_owner(
    core: CoreClient,
    document: DocumentPort | None,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
) -> GrantSnapshot:
    if document is None:
        raise AppError(503)
    return await _teacher_grants(core, document, user, class_id, correlation_id)


def _verify_grants_still_current(scoped: list[KnowledgeUnit], current: GrantSnapshot) -> None:
    allowed = {(str(grant.document_version_id), grant.source_id) for grant in current.grants}
    if not {(unit.document_version_id, unit.source_id) for unit in scoped} <= allowed:
        raise AppError(403)


def _section_group(unit: KnowledgeUnit) -> tuple[list[str], str]:
    raw_path = [str(seg) for seg in unit.section_path if str(seg).strip()]
    if not raw_path:
        return ["Nội dung tài liệu"], "Nội dung tài liệu"
    if not unit.exercise:
        return raw_path, raw_path[-1]
    label = exercise_owner_label(unit)
    for idx in range(len(raw_path) - 1, -1, -1):
        if raw_path[idx] == label:
            return raw_path[: idx + 1], label
    return raw_path, label


async def list_sections(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    scope_entries: list[dict],
    content: str,
    correlation_id: str,
) -> list[dict]:
    try:
        spec = parse_quiz_spec(
            {
                "class_id": str(class_id),
                "purpose": "PRACTICE",
                "grade": 10,
                "subject": "",
                "language": "vi",
                "scope": scope_entries,
                "matrix": [],
                "content": content,
            }
        )
    except ValueError:
        raise AppError(422) from None
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database, runtime, document, scoped_grants, correlation_id, require_encoder=False
    )

    def build_summary() -> tuple[list[KnowledgeUnit], list[dict]]:
        try:
            scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        except AppError as exc:
            if exc.status_code == 409:
                return [], []
            raise
        if content == "exercise":
            scoped = [u for u in scoped if u.exercise]
        elif content == "theory":
            scoped = [u for u in scoped if not u.exercise]
        grouped: dict[tuple[str, tuple[str, ...]], dict] = {}
        for unit in scoped:
            section_path, label = _section_group(unit)
            key = (unit.document_version_id, tuple(section_path))
            entry = grouped.get(key)
            if entry is None:
                entry = {
                    "document_version_id": UUID(unit.document_version_id),
                    "section_path": section_path,
                    "label": label,
                    "theory_units": 0,
                    "exercise_units": 0,
                }
                grouped[key] = entry
            if unit.exercise:
                entry["exercise_units"] += 1
            else:
                entry["theory_units"] += 1
        return scoped, list(grouped.values())

    scoped, summaries = await run_in_threadpool(build_summary)
    if scoped:
        current = await _teacher_grants(core, document, user, class_id, correlation_id)
        _verify_grants_still_current(scoped, current)
    return summaries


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
    *,
    item_types: tuple[str, ...] | None = None,
) -> list[MatrixRow]:
    forms = spec.options.parallel_forms
    total_needed = total * forms
    if (
        str(class_id) != spec.class_id
        or type(total) is not int
        or not 1 <= total <= MAX_ITEMS_PER_JOB
        or total_needed > MAX_ITEMS_PER_JOB
    ):
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database, runtime, document, scoped_grants, correlation_id, require_encoder=False
    )

    def generate_proposal():
        scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        lesson_units = [u for u in scoped if not u.exercise]
        exercise_units = [u for u in scoped if u.exercise]
        if spec.content == "exercise" and not exercise_units:
            raise AppError(409)
        exercise_total = _exercise_share(spec.content, total, bool(exercise_units))
        theory_total = total - exercise_total
        selected = (
            _select_proposal_units(lesson_units, theory_total * forms, spec.focus_topic)
            if theory_total
            else []
        ) + (
            _select_proposal_units(exercise_units, exercise_total * forms, spec.focus_topic)
            if exercise_total
            else []
        )
        if not selected:
            raise AppError(409)
        pipeline = runtime.pipeline()
        use_sentence_ids = (
            runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
        )
        fact_cache = _cached_facts_for(
            database, runtime, selected, use_sentence_ids=use_sentence_ids
        )
        results: dict[str, dict] = {}
        total_facts = 0
        units_with_facts = 0
        target_facts = max(total_needed * 3, 6)
        min_units = min(len(selected), max(4, min(total_needed, len(selected))))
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
                            allow_exercise=True,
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
                        allow_exercise=True,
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
                allow_exercise=True,
            )
            results[unit.id] = extracted
            if extracted["facts"]:
                total_facts += len(extracted["facts"])
                units_with_facts += 1
        runtime.update_quiz_facts(fact_cache, version_by_key=version_by_key)
        _persist_fact_cache(database, selected, fact_cache, use_sentence_ids=use_sentence_ids)
        with database.SessionLocal.begin() as session:
            for result in results.values():
                save_provenance(session, result["provenance"])
        facts_by_ku = {unit_id: result["facts"] for unit_id, result in results.items()}
        types_arg = item_types or ("single_choice",)
        exercise_rows = (
            propose_matrix(
                selected,
                facts_by_ku,
                total=exercise_total,
                item_types=types_arg,
                source="exercise",
                forms=forms,
            )
            if exercise_total
            else []
        )
        # Whatever the exercises cannot fill goes to theory rows (mixed mode only).
        theory_total = total - sum(row.count for row in exercise_rows)
        if spec.content == "exercise":
            theory_total = 0
        theory_rows = (
            propose_matrix(
                selected,
                facts_by_ku,
                total=theory_total,
                item_types=types_arg,
                forms=forms,
            )
            if theory_total
            else []
        )
        proposal = exercise_rows + theory_rows
        if not proposal:
            raise AppError(409)
        return scoped, proposal

    try:
        sync_deadline = time.monotonic() + float(
            getattr(runtime.settings, "ai_sync_quiz_deadline_seconds", 90.0)
        )

        def generate_bounded():
            with deadline_scope(sync_deadline):
                return generate_proposal()

        scoped, proposal = await runtime.executor.run(generate_bounded)
    except (DeadlineExceeded, GenerationUnavailable, SchedulerBusy):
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
    *,
    job_mode: str = "QUICK_QUIZ",
    blueprint_json: dict | None = None,
) -> UUID:
    try:
        spec = parse_quiz_spec(spec_json)
    except ValueError:
        raise AppError(422) from None
    if str(class_id) != spec.class_id or not spec.matrix:
        raise AppError(422)
    if job_mode not in _JOB_MODES or (
        blueprint_json is not None and not isinstance(blueprint_json, dict)
    ):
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
                total_items=sum(row.count for row in spec.matrix) * spec.options.parallel_forms,
                job_mode=job_mode,
                blueprint_json=blueprint_json,
            )
            session.add(job)
            session.flush()
            return job.id

    return await run_in_threadpool(persist)


def _json_safe(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


async def _optional_bank_coverage(
    learning: LearningPort | None,
    class_id: UUID,
    school_id: UUID,
    correlation_id: str,
) -> BankCoverageResponse | None:
    """Learning's question-bank summary; generation proceeds without it (fail-open)."""
    if learning is None or not callable(getattr(learning, "get_bank_coverage", None)):
        return None
    try:
        coverage = await learning.get_bank_coverage(class_id, school_id, correlation_id)
    except AppError:
        return None
    if not isinstance(coverage, BankCoverageResponse) or (
        coverage.class_id,
        coverage.school_id,
    ) != (class_id, school_id):
        return None
    return coverage


def _normalize_shortages(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    normalized: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        section = entry.get("section")
        if isinstance(section, (tuple, list)):
            section = [str(part) for part in section]
        elif section is not None:
            section = str(section)
        try:
            row_index = int(entry["row_index"])
            requested = int(entry["requested"])
            filled = int(entry["filled"])
        except (KeyError, TypeError, ValueError):
            continue
        normalized.append(
            {
                "row_index": row_index,
                "section": section,
                "type": str(entry.get("type") or ""),
                "level": str(entry.get("level") or ""),
                "requested": requested,
                "filled": filled,
            }
        )
    return normalized


def _slot_row_index(slot_id: object) -> int | None:
    match = _SLOT_ROW_RE.fullmatch(slot_id) if isinstance(slot_id, str) else None
    return int(match.group(1)) if match is not None else None


def _slot_layout(source: dict) -> dict:
    """Blueprint placement of a slot (row, exam part, points, answer format), when known."""
    layout: dict = {}
    row_index = source.get("row_index")
    if type(row_index) is not int:
        row_index = _slot_row_index(source.get("slot_id"))
    if row_index is not None and row_index >= 0:
        layout["row_index"] = row_index
    section_key = source.get("section_key")
    if isinstance(section_key, str) and 1 <= len(section_key.strip()) <= 32:
        layout["section_key"] = section_key.strip()
    points = source.get("points")
    if (
        isinstance(points, (int, float))
        and not isinstance(points, bool)
        and 0 < float(points) <= 9999.99
    ):
        layout["points"] = float(points)
    if source.get("answer_format") in ("text", "thpt_4char_numeric"):
        layout["answer_format"] = source["answer_format"]
    if source.get("visual_mode") in ("prefer", "required", "off"):
        layout["visual_mode"] = source["visual_mode"]
    return layout


def _matrix_row(spec: QuizSpec | None, row_index: object) -> MatrixRow | None:
    if spec is None or type(row_index) is not int or not 0 <= row_index < len(spec.matrix):
        return None
    return spec.matrix[row_index]


def _draft_layout(spec: QuizSpec | None, slot_id: str, meta: dict, item_type: object) -> dict:
    """Stored slot layout, completed from the job's matrix row for drafts saved before 0005."""
    layout = _slot_layout({**meta, "slot_id": slot_id})
    row = _matrix_row(spec, layout.get("row_index"))
    if row is not None:
        layout.setdefault("section_key", row.section_key or default_section_key(row.type))
        if row.points is not None:
            layout.setdefault("points", float(row.points))
        if row.answer_format:
            layout.setdefault("answer_format", row.answer_format)
        if row.visual_mode in ("prefer", "required", "off"):
            layout.setdefault("visual_mode", row.visual_mode)
    layout.setdefault("section_key", default_section_key(str(item_type or "")))
    return layout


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
                "source": draft.get("source") or "theory",
                "form_index": int(draft.get("form_index") or 1),
                "ku_id": draft.get("ku_id"),
                "fact_ids": list(draft.get("fact_ids") or []),
                "regenerations": int(draft.get("regenerations") or 0),
                "flags": list(draft.get("flags") or []),
                **_slot_layout(draft),
                **(
                    {"duplicate_of": draft["duplicate_of"]}
                    if isinstance(draft.get("duplicate_of"), str)
                    else {}
                ),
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
    learning: LearningPort | None = None,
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
                select(QuizItemDraft.id, QuizItemDraft.item_json, QuizJob.spec_json)
                .join(QuizJob, QuizJob.id == QuizItemDraft.quiz_job_id)
                .where(
                    QuizJob.school_id == user.school_id,
                    QuizJob.class_id == class_id,
                    QuizJob.id != job_id,
                    QuizItemDraft.status.in_(
                        (
                            DraftStatus.ACCEPTED,
                            DraftStatus.EDITED_ACCEPTED,
                            DraftStatus.EXPORT_PENDING,
                            DraftStatus.EXPORTED,
                        )
                    ),
                )
                .order_by(QuizItemDraft.updated_at.desc())
                .limit(200)
            ).all()
            bank_candidates = [
                (
                    str(draft_id),
                    item_text(item_json),
                    spec_json.get("scope") if isinstance(spec_json, dict) else None,
                )
                for draft_id, item_json, spec_json in bank_rows
                if isinstance(item_json, dict) and item_json.get("type")
            ]
            return claimed, completed, bank_candidates

    job, completed, bank_candidates = await run_in_threadpool(claim)
    if job is None:
        raise AppError(409)
    bank_texts: list[tuple[str, str]] = []
    # Units whose facts this run may persist to ai.quiz_unit_fact_cache (set by generate()).
    fact_scope: dict = {"units": [], "use_sentence_ids": False}

    def persist_job_facts() -> None:
        _persist_fact_cache(
            database,
            fact_scope["units"],
            job.fact_cache,
            use_sentence_ids=fact_scope["use_sentence_ids"],
        )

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

    def still_owned() -> bool:
        # Read-only twin of refresh(): false once the job was cancelled, failed,
        # requeued or claimed by another run, in this process or any other.
        with database.SessionLocal() as session:
            return (
                session.scalar(
                    select(QuizJob.id).where(
                        *key, QuizJob.status == JobStatus.RUNNING, QuizJob.run_id == run_id
                    )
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
        if event["kind"] == "facts_ready":
            # Checkpoint facts now so a crash during item generation keeps them.
            persist_job_facts()

    def generate(scope: GrantSnapshot, spec: QuizSpec, cancelled) -> tuple[list[KnowledgeUnit], dict]:
        try:
            scoped = (
                load_quiz_units(database, runtime, scope, spec, canonical_records, page_figures)
                if page_figures
                else load_quiz_units(database, runtime, scope, spec, canonical_records)
            )
        except AppError as exc:
            if exc.status_code == 409:
                raise _QuizJobFailure("NO_USABLE_UNITS") from None
            raise
        matched_units_by_row, matrix_units = _match_matrix_rows(spec, scoped)
        if scoped and not matrix_units:
            raise _QuizJobFailure("NO_USABLE_UNITS")
        pipeline = runtime.pipeline()
        if (
            job.job_mode == "THPT_EXAM"
            and getattr(runtime.settings, "ai_quiz_insight_pipeline", False)
            and getattr(pipeline, "generator", None) is not None
        ):
            from app.modules.quiz.insight_runner import run_insight_exam_job

            insight_result = run_insight_exam_job(
                pipeline.generator,
                job_id=str(job_id),
                cancelled=cancelled,
                progress=progress,
            )
            return scoped, insight_result
        use_sentence_ids = (
            runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
        )
        cached_facts = _cached_facts_for(
            database, runtime, matrix_units, use_sentence_ids=use_sentence_ids
        )
        for cache_k, cached_list in cached_facts.items():
            job.fact_cache.setdefault(cache_k, cached_list)
        fact_scope.update(units=matrix_units, use_sentence_ids=use_sentence_ids)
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
            "cancelled": cancelled,
        }
        if _is_external_inference(pipeline):
            run_kwargs["verify"] = runtime.settings.ai_quiz_external_verify
        if cancelled.is_set():
            raise GenerationCancelled()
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
        persist_job_facts()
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
            shortages = _normalize_shortages(result.get("shortages"))
            row.exam_critic_json = _json_safe(result.get("exam_critic"))
            if not drafts:
                row.status = JobStatus.FAILED
                row.error_code = "NO_USABLE_UNITS"
                row.completed_items = 0
                row.shortages_json = shortages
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
                    meta["source"] = draft.get("source") or meta.get("source") or "theory"
                    meta["form_index"] = int(draft.get("form_index") or meta.get("form_index") or 1)
                    if isinstance(draft.get("duplicate_of"), str):
                        meta["duplicate_of"] = draft["duplicate_of"]
                    else:
                        meta.pop("duplicate_of", None)
                    for layout_key, layout_value in _slot_layout(draft).items():
                        meta.setdefault(layout_key, layout_value)
                    existing.slot_meta_json = meta
                    continue
                _insert_draft_row(session, job_id, draft)
            row.status = JobStatus.COMPLETED
            row.completed_items = len(drafts)
            row.shortages_json = shortages
            row.fact_cache = job.fact_cache

    with runtime.cancellations.track(job_id) as cancelled:
        try:
            async with (
                operation_heartbeat(runtime.settings.ai_stale_operation_seconds, refresh),
                cancel_when_released(_cancel_poll_seconds(runtime), still_owned, cancelled),
            ):
                scope = await _teacher_grants(core, document, user, class_id, correlation_id)
                allowed_doc_versions = {str(grant.document_version_id) for grant in scope.grants}
                bank_texts = [
                    (draft_id, text)
                    for draft_id, text, job_scope in bank_candidates
                    if isinstance(job_scope, list)
                    and bool(job_scope)
                    and all(
                        isinstance(entry, dict)
                        and entry.get("document_version_id")
                        and str(entry["document_version_id"]) in allowed_doc_versions
                        for entry in job_scope
                    )
                ]
                spec = parse_quiz_spec(job.spec_json)
                scoped_grants = _scoped_grants(scope, spec)
                canonical_records = await ensure_canonical_cache(
                    database,
                    runtime,
                    document,
                    scoped_grants,
                    correlation_id,
                    require_encoder=False,
                )
                page_figures = await ensure_page_figures(
                    runtime,
                    document,
                    scoped_grants,
                    correlation_id,
                    canonical_records=canonical_records,
                )
                coverage = await _optional_bank_coverage(
                    learning, class_id, scope.school_id, correlation_id
                )
                if coverage is not None:
                    bank_texts = [
                        *bank_texts,
                        *(
                            (f"bank:{row.item_id}", row.text)
                            for row in coverage.recent_texts
                            if row.text.strip()
                        ),
                    ]
                if cancelled.is_set():
                    raise GenerationCancelled()
                with deadline_scope(
                    time.monotonic() + float(getattr(runtime.settings, "ai_quiz_job_max_seconds", 1800))
                ):
                    scoped, result = await runtime.background_executor.run(
                        generate, scope, spec, cancelled
                    )
                if cancelled.is_set():
                    raise GenerationCancelled()
                current = await _teacher_grants(core, document, user, class_id, correlation_id)
            try:
                _verify_grants_still_current(scoped, current)
            except AppError:
                raise _QuizJobFailure("SOURCE_ACCESS_REVOKED", clear_unreviewed_drafts=True) from None
            await run_in_threadpool(finish, result)
        except GenerationCancelled:
            await run_in_threadpool(finish, None, error_code="JOB_CANCELLED")
            return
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
        except (DeadlineExceeded, GenerationUnavailable, SchedulerBusy):
            await run_in_threadpool(finish, None, transient=True)
            raise AppError(503) from None
        except AppError as exc:
            if cancelled.is_set() and exc.status_code == 409:
                await run_in_threadpool(finish, None, error_code="JOB_CANCELLED")
                return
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
        finally:
            await run_in_threadpool(trim_process_memory)


async def cancel_job(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    correlation_id: str,
    *,
    document: DocumentPort | None = None,
) -> dict:
    access = await require_active_teacher(core, user, class_id, correlation_id)

    def load_owner_check() -> tuple[UUID, set[str]]:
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
            return job.requested_by, _job_scope_version_ids(job)

    requested_by, scope_versions = await run_in_threadpool(load_owner_check)
    scope: GrantSnapshot | None = None
    if requested_by != user.id and scope_versions:
        scope = await _optional_teacher_scope_for_other_owner(
            core, document, user, class_id, correlation_id
        )
        allowed = {str(grant.document_version_id) for grant in scope.grants}
        if not scope_versions <= allowed:
            raise AppError(403)

    def mark_cancelled() -> dict:
        with database.SessionLocal.begin() as session:
            job = session.scalar(
                select(QuizJob)
                .where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == access.school_id,
                    QuizJob.class_id == class_id,
                )
                .with_for_update()
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                job.status = JobStatus.FAILED
                job.run_id = None
                job.error_code = "JOB_CANCELLED"
                job.updated_at = datetime.now(UTC)
                return {"cancelled": True, "status": job.status}
            return {"cancelled": False, "status": job.status}

    outcome = await run_in_threadpool(mark_cancelled)
    if outcome["cancelled"]:
        runtime.cancellations.cancel(job_id)
    return outcome


async def list_jobs(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
    *,
    limit: int = 20,
    document: DocumentPort | None = None,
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
                    .limit(max(limit * 3, 50))
                )
            )

    jobs = await run_in_threadpool(read)
    other_with_scope = [
        job for job in jobs if job.requested_by != user.id and _job_scope_version_ids(job)
    ]
    if not other_with_scope:
        return jobs[:limit]
    scope = await _optional_teacher_scope_for_other_owner(
        core, document, user, class_id, correlation_id
    )
    visible = [
        job
        for job in jobs
        if job.requested_by == user.id or not _job_uses_unowned_sources(job, scope)
    ]
    return visible[:limit]


async def get_job(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    correlation_id: str,
    *,
    document: DocumentPort | None = None,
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

    job = await run_in_threadpool(read)
    if job.requested_by != user.id and _job_scope_version_ids(job):
        scope = await _optional_teacher_scope_for_other_owner(
            core, document, user, class_id, correlation_id
        )
        _require_job_access(job, user, scope)
    return job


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
                select(QuizJob).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            drafts = session.scalars(
                select(QuizItemDraft)
                .where(
                    QuizItemDraft.quiz_job_id == job_id,
                )
                .order_by(QuizItemDraft.slot_id)
            )
            return [_draft_view(draft, scope) for draft in drafts]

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


_EDIT_CONTRACT_MESSAGES: dict[str, str] = {
    "edit_type_mismatch": "Loại câu hỏi không khớp với câu gốc.",
    "edit_invalid_blocks": (
        "Khối bảng hoặc hình minh họa không hợp lệ (tối đa 3 khối, chữ chú thích chuẩn)."
    ),
    "edit_invalid_key": "Đáp án đúng không hợp lệ hoặc còn trống.",
    "edit_invalid_distractors": (
        "Số lượng phương án nhiễu không hợp lệ (cần 2–4 nhiễu cho trắc nghiệm 1 đáp án)."
    ),
    "duplicate_options": "Các phương án lựa chọn không được trùng nhau.",
    "duplicate_distractors": "Các phương án lựa chọn không được trùng nhau.",
    "edit_invalid_statements": "Câu Đúng/Sai phải có đủ 4 mệnh đề.",
    "true_false_balance": "Câu Đúng/Sai cần có ít nhất 1 mệnh đề Đúng và 1 mệnh đề Sai.",
    "duplicate_statements": "Các mệnh đề Đúng/Sai không được trùng nhau.",
    "edit_invalid_answer": "Đáp án trả lời ngắn hoặc sai số không hợp lệ.",
    "essay_answer_key_forbidden": "Câu tự luận ngắn không dùng trường đáp án trắc nghiệm.",
    "edit_invalid_text": (
        "Nội dung văn bản trống hoặc chứa ký tự / công thức LaTeX chưa hợp lệ."
    ),
}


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
    if decision == "reject" and reason is None:
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def persist() -> DraftStatus:
        with database.SessionLocal.begin() as session:
            draft = _locked_draft(session, scope, draft_id)
            job = session.get(QuizJob, draft.quiz_job_id)
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                raise AppError(409)
            if decision in {"accept", "edit"} or job.requested_by != user.id:
                _verify_item_sources(draft.item_json, scope)
            try:
                result = review.review(
                    {
                        "status": draft.status,
                        "item": draft.item_json,
                        "original_item": draft.original_item_json,
                    },
                    decision,
                    reviewer_id=str(user.id),
                    reason=reason,
                    edited_item=edited_item,
                )
            except ContractError as exc:
                msg = _EDIT_CONTRACT_MESSAGES.get(
                    exc.code,
                    "Nội dung chỉnh sửa chưa đáp ứng quy tắc kiểm định câu hỏi.",
                )
                raise AppError(422, code="VALIDATION_ERROR", message=msg) from None
            except (ValueError, KeyError, TypeError):
                raise AppError(409) from None
            draft.status = DraftStatus(result["status"])
            if draft.status == DraftStatus.EDITED_ACCEPTED:
                base_original = draft.original_item_json or draft.item_json
                draft.original_item_json = base_original
                draft.item_json = _preserve_original_sources(base_original, result["item"])
            draft.reviewer_id = user.id
            draft.review_reason = result.get("review_reason")
            return draft.status

    return await run_in_threadpool(persist)


async def review_drafts_batch(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    draft_ids: list[UUID],
    decision: str,
    correlation_id: str,
    *,
    reason: str | None = None,
) -> dict:
    if decision not in {"accept", "reject"}:
        raise AppError(422)
    if reason is not None and reason not in review.REJECT_REASONS:
        raise AppError(422)
    if decision == "reject" and reason is None:
        raise AppError(422)
    unique_ids = list(dict.fromkeys(draft_ids))
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def persist_batch() -> dict:
        with database.SessionLocal.begin() as session:
            job = session.scalar(
                select(QuizJob).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                raise AppError(409)
            rows = {
                row.id: row
                for row in session.scalars(
                    select(QuizItemDraft)
                    .where(QuizItemDraft.quiz_job_id == job_id, QuizItemDraft.id.in_(unique_ids))
                    .with_for_update()
                ).all()
            }
            updated = 0
            results: list[dict] = []
            for target_id in unique_ids:
                draft = rows.get(target_id)
                if draft is None:
                    results.append(
                        {"draft_id": target_id, "ok": False, "status": None, "error_code": "NOT_FOUND"}
                    )
                    continue
                if decision == "accept":
                    try:
                        _verify_item_sources(draft.item_json, scope)
                    except AppError:
                        results.append(
                            {
                                "draft_id": target_id,
                                "ok": False,
                                "status": draft.status,
                                "error_code": "SOURCE_ACCESS_REVOKED",
                            }
                        )
                        continue
                try:
                    res = review.review(
                        {
                            "status": draft.status,
                            "item": draft.item_json,
                            "original_item": draft.original_item_json,
                        },
                        decision,
                        reviewer_id=str(user.id),
                        reason=reason,
                    )
                except ContractError:
                    results.append(
                        {
                            "draft_id": target_id,
                            "ok": False,
                            "status": draft.status,
                            "error_code": "VALIDATION_ERROR",
                        }
                    )
                    continue
                except (ValueError, KeyError, TypeError):
                    results.append(
                        {
                            "draft_id": target_id,
                            "ok": False,
                            "status": draft.status,
                            "error_code": "CONFLICT",
                        }
                    )
                    continue
                draft.status = DraftStatus(res["status"])
                draft.reviewer_id = user.id
                draft.review_reason = res.get("review_reason")
                updated += 1
                results.append(
                    {"draft_id": target_id, "ok": True, "status": draft.status, "error_code": None}
                )
            return {"updated": updated, "results": results}

    return await run_in_threadpool(persist_batch)


async def export_drafts_batch(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    draft_ids: list[UUID],
    correlation_id: str,
) -> dict:
    unique_ids = list(dict.fromkeys(draft_ids))
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def load_job_drafts() -> set[UUID]:
        with database.SessionLocal() as session:
            job = session.scalar(
                select(QuizJob).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            return set(
                session.scalars(
                    select(QuizItemDraft.id).where(
                        QuizItemDraft.quiz_job_id == job_id,
                        QuizItemDraft.id.in_(unique_ids),
                    )
                ).all()
            )

    owned_ids = await run_in_threadpool(load_job_drafts)
    exported = 0
    failed = 0
    results: list[dict] = []
    for target_id in unique_ids:
        if target_id not in owned_ids:
            failed += 1
            results.append(
                {
                    "draft_id": target_id,
                    "ok": False,
                    "receipt": None,
                    "error_code": "NOT_FOUND",
                }
            )
            continue
        try:
            receipt = await export_draft(
                database,
                core,
                document,
                learning,
                user,
                class_id,
                target_id,
                correlation_id,
            )
            exported += 1
            results.append(
                {"draft_id": target_id, "ok": True, "receipt": receipt, "error_code": None}
            )
        except AppError as exc:
            failed += 1
            results.append(
                {
                    "draft_id": target_id,
                    "ok": False,
                    "receipt": None,
                    "error_code": exc.code,
                }
            )
    return {"exported": exported, "failed": failed, "results": results}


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
            job = session.get(QuizJob, draft.quiz_job_id)
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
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
    meta = draft.slot_meta_json if isinstance(draft.slot_meta_json, dict) else {}
    source = "exercise" if meta.get("source") == "exercise" else "theory"
    duplicate_of = meta.get("duplicate_of") if isinstance(meta.get("duplicate_of"), str) else None
    layout = _slot_layout({**meta, "slot_id": draft.slot_id})
    return {
        "row_index": layout.get("row_index"),
        "section_key": layout.get("section_key"),
        "points": layout.get("points"),
        "answer_format": layout.get("answer_format"),
        "id": draft.id,
        "slot_id": draft.slot_id,
        "status": draft.status,
        "level": draft.level,
        "item": item,
        "review_reason": draft.review_reason,
        "learning_item_id": draft.learning_item_id,
        "flags": list(meta.get("flags") or []),
        "source": source,
        "regenerations": int(meta.get("regenerations") or 0),
        "form_index": int(meta.get("form_index") or 1),
        "duplicate_of": duplicate_of,
    }


def _load_regenerate_target(
    database: Database,
    scope: GrantSnapshot,
    draft_id: UUID,
    *,
    user: CurrentUser | None = None,
) -> dict:
    """The REGENERATE draft and what regenerating it needs from its job."""
    with database.SessionLocal() as session:
        draft = _locked_draft(session, scope, draft_id)
        if draft.status != DraftStatus.REGENERATE:
            raise AppError(409)
        job = session.get(QuizJob, draft.quiz_job_id)
        if job is None:
            raise AppError(404)
        if user is not None:
            _require_job_access(job, user, scope)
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


def _parse_job_spec(spec_json: dict) -> QuizSpec:
    try:
        return parse_quiz_spec(spec_json)
    except ValueError:
        raise AppError(422) from None


def _regenerate_in_thread(
    runtime: RagRuntime,
    database: Database,
    scope: GrantSnapshot,
    spec: QuizSpec,
    canonical_records: dict[UUID, list[dict]] | None,
    target: dict,
    draft_id: UUID,
    clean_instruction: str | None,
    scoped: list[KnowledgeUnit] | None = None,
    *,
    page_figures: dict[UUID, dict[str, Any]] | None = None,
) -> dict:
    """Model work for one REGENERATE draft; runs on the RAG executor.

    ``scoped`` lets a cell regeneration build the job's knowledge units once for
    all its drafts instead of once per draft.
    """
    if scoped is None:
        scoped = (
            load_quiz_units(database, runtime, scope, spec, canonical_records, page_figures)
            if page_figures
            else load_quiz_units(database, runtime, scope, spec, canonical_records)
        )
    meta = target["slot_meta_json"]
    item_type = (
        meta.get("type")
        or (target["item_json"].get("type") if isinstance(target["item_json"], dict) else None)
        or (spec.matrix[0].type if spec.matrix else "single_choice")
    )
    layout = _draft_layout(spec, target["slot_id"], meta, item_type)
    unit = next((u for u in scoped if u.id == meta.get("ku_id")), None)
    if unit is None:
        slot_match = _SLOT_ROW_RE.fullmatch(target["slot_id"])
        if slot_match is not None:
            row_idx = int(slot_match.group(1))
            if 0 <= row_idx < len(spec.matrix):
                row = spec.matrix[row_idx]
                unit = next(
                    (
                        u
                        for u in scoped
                        if u.exercise == (row.source == "exercise")
                        and section_matches(u, row.section)
                    ),
                    None,
                )
    if unit is None:
        raise AppError(409)
    pipeline = runtime.pipeline()
    use_sentence_ids = (
        runtime.settings.ai_sentence_id_citations and _is_external_inference(pipeline)
    )
    unit_key = _fact_key(unit, use_sentence_ids=use_sentence_ids)
    fact_cache = _cached_facts_for(database, runtime, [unit], use_sentence_ids=use_sentence_ids)
    job_cached = target["fact_cache"].get(unit_key)
    if job_cached is not None and not _suspicious_empty_facts(unit, job_cached):
        fact_cache[unit_key] = job_cached
    was_cached = unit_key in fact_cache
    extracted = extract_facts(
        pipeline,
        unit,
        grade=spec.grade,
        subject=spec.subject,
        cache=fact_cache,
        priority=P1_TEACHER,
        use_sentence_ids=use_sentence_ids,
        allow_exercise=True,
    )
    runtime.update_quiz_facts(
        fact_cache,
        version_by_key={unit_key: UUID(unit.document_version_id)},
    )
    if not was_cached:
        _persist_fact_cache(database, [unit], fact_cache, use_sentence_ids=use_sentence_ids)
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
        "source": "exercise" if unit.exercise else "theory",
        "form_index": int(meta.get("form_index") or 1),
        **layout,
    }
    regen_kwargs: dict = {}
    if _is_external_inference(pipeline):
        regen_kwargs.update(
            verify=runtime.settings.ai_quiz_external_verify,
            use_sentence_ids=use_sentence_ids,
        )
    if clean_instruction is not None:
        regen_kwargs["instruction"] = clean_instruction
    fresh = rag_job.regenerate(pipeline, spec, draft_dict, unit, facts, **regen_kwargs)
    return {
        "scoped": scoped,
        "fresh": fresh,
        # Only this unit's entries: merged into the job cache, never replacing it.
        "fact_cache": fact_cache,
        "fact_provenance": extracted.get("provenance", []),
        "unit_id": unit.id,
        "unit_source": draft_dict["source"],
        "item_type": item_type,
        "layout": layout,
        "meta": meta,
    }


def _persist_regenerated(
    database: Database, current: GrantSnapshot, draft_id: UUID, outcome: dict
) -> dict:
    fresh, meta, layout = outcome["fresh"], outcome["meta"], outcome["layout"]
    with database.SessionLocal.begin() as session:
        draft = _locked_draft(session, current, draft_id)
        if draft.status != DraftStatus.REGENERATE:
            raise AppError(409)
        job = session.get(QuizJob, draft.quiz_job_id)
        save_provenance(
            session, [*outcome["fact_provenance"], *fresh.get("generation_records", [])]
        )
        draft.status = DraftStatus(fresh["status"])
        draft.item_json = fresh["item"]
        draft.original_item_json = None
        draft.seed = fresh["seed"]
        draft.reviewer_id = None
        draft.review_reason = None
        draft.slot_meta_json = {
            "type": fresh.get("type") or outcome["item_type"],
            "source": fresh.get("source") or outcome["unit_source"],
            "form_index": int(fresh.get("form_index") or meta.get("form_index") or 1),
            "ku_id": outcome["unit_id"],
            "fact_ids": list(fresh.get("fact_ids") or []),
            "regenerations": int(fresh.get("regenerations") or 0),
            "flags": list(fresh.get("flags") or []),
            **layout,
            **_slot_layout(fresh),
            **(
                {"provenance": fresh["provenance"]}
                if isinstance(fresh.get("provenance"), dict)
                else {}
            ),
        }
        if job is not None and outcome["fact_cache"]:
            # Merge: drafts of one cell regenerate in parallel and each adds its own unit.
            job.fact_cache = {**(job.fact_cache or {}), **outcome["fact_cache"]}
        return _draft_view(draft, current)


async def regenerate_draft(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    draft_id: UUID,
    correlation_id: str,
    *,
    instruction: str | None = None,
) -> dict:
    try:
        clean_instruction = parse_instruction(instruction)
    except ValueError:
        raise AppError(422) from None
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    target = await run_in_threadpool(_load_regenerate_target, database, scope, draft_id, user=user)
    spec = _parse_job_spec(target["spec_json"])
    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database,
        runtime,
        document,
        scoped_grants,
        correlation_id,
        require_encoder=False,
    )
    sync_deadline = time.monotonic() + float(
        getattr(runtime.settings, "ai_sync_quiz_deadline_seconds", 90.0)
    )
    page_figures = await ensure_page_figures(
        runtime,
        document,
        scoped_grants,
        correlation_id,
        canonical_records=canonical_records,
        deadline=sync_deadline,
    )
    try:

        def run_regen() -> dict:
            with deadline_scope(sync_deadline):
                return _regenerate_in_thread(
                    runtime,
                    database,
                    scope,
                    spec,
                    canonical_records,
                    target,
                    draft_id,
                    clean_instruction,
                    page_figures=page_figures,
                )

        outcome = await runtime.executor.run(run_regen)
    except (DeadlineExceeded, GenerationUnavailable, SchedulerBusy):
        raise AppError(503) from None

    current = await _teacher_grants(core, document, user, class_id, correlation_id)
    _verify_grants_still_current(outcome["scoped"], current)
    return await run_in_threadpool(_persist_regenerated, database, current, draft_id, outcome)


def _export_payload_for_draft(draft: QuizItemDraft, scope: GrantSnapshot) -> dict:
    if draft.reviewer_id is None:
        raise AppError(409)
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
    # source spans but never copy canonical passage text into its separate store.
    grants_by_source = {grant.source_id: grant for grant in scope.grants}
    for source in payload["sources"]:
        source.pop("quote", None)
        if grant := grants_by_source.get(source["source_id"]):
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


def _preflight_sentence_ids(runtime: RagRuntime) -> bool:
    """Which fact-cache key family a job would use, without reserving an LLM slot."""
    settings = runtime.settings
    try:
        pipeline = runtime.pipeline()
    except AppError:
        # No pipeline (disabled or misconfigured): only the local model uses quote citations.
        return bool(settings.ai_sentence_id_citations) and settings.llama_mode != "local"
    return bool(settings.ai_sentence_id_citations and _is_external_inference(pipeline))


async def preflight_quiz(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort | None,
    user: CurrentUser,
    class_id: UUID,
    spec: QuizSpec,
    correlation_id: str,
    *,
    include_bank_coverage: bool = True,
) -> dict:
    """Zero-LLM coverage report for a matrix: units, cached facts and bank items per row."""
    if str(class_id) != spec.class_id or not spec.matrix:
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)
    scoped_grants = _scoped_grants(scope, spec)
    canonical_records = await ensure_canonical_cache(
        database, runtime, document, scoped_grants, correlation_id, require_encoder=False
    )
    bank_summary: dict | None = None
    if include_bank_coverage:
        coverage = await _optional_bank_coverage(
            learning, class_id, scope.school_id, correlation_id
        )
        if coverage is not None:
            bank_summary = coverage.model_dump(mode="json", exclude={"recent_texts"})

    def analyze() -> tuple[list[KnowledgeUnit], dict]:
        try:
            scoped = load_quiz_units(database, runtime, scope, spec, canonical_records)
        except AppError as exc:
            if exc.status_code != 409:
                raise
            scoped = []
        matched_units_by_row, matrix_units = _match_matrix_rows(spec, scoped)
        use_sentence_ids = _preflight_sentence_ids(runtime)
        cached = _cached_facts_for(
            database, runtime, matrix_units, use_sentence_ids=use_sentence_ids
        )
        report = analyze_coverage(
            spec,
            scoped,
            cached,
            use_sentence_ids=use_sentence_ids,
            matched_units_by_row=matched_units_by_row,
            bank_summary=bank_summary,
        )
        report["summary"]["bank_coverage_available"] = bank_summary is not None
        return scoped, report

    scoped, report = await run_in_threadpool(analyze)
    if scoped:
        current = await _teacher_grants(core, document, user, class_id, correlation_id)
        _verify_grants_still_current(scoped, current)
    return report


def _draft_row_index(draft: QuizItemDraft) -> int | None:
    meta = draft.slot_meta_json if isinstance(draft.slot_meta_json, dict) else {}
    row_index = meta.get("row_index")
    return row_index if type(row_index) is int else _slot_row_index(draft.slot_id)


def _slot_order(draft: QuizItemDraft) -> tuple[int, int, str]:
    row_index = _draft_row_index(draft)
    match = _SLOT_ROW_RE.fullmatch(draft.slot_id)
    position = int(draft.slot_id.rsplit("-", 1)[1]) if match is not None else 0
    return (row_index if row_index is not None else MAX_ITEMS_PER_JOB, position, draft.slot_id)


async def regenerate_cell(
    runtime: RagRuntime,
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    row_index: int,
    correlation_id: str,
    *,
    instruction: str | None = None,
) -> list[dict]:
    """Regenerate every unreviewed draft of one matrix cell; reviewed drafts stay untouched.

    The job's knowledge units are built once for the whole cell. A draft whose
    regeneration fails goes back to the status it had before, with its old item,
    so a busy model never leaves a PASSED draft stuck in REGENERATE.
    """
    try:
        clean_instruction = parse_instruction(instruction)
    except ValueError:
        raise AppError(422) from None
    if type(row_index) is not int or not 0 <= row_index < MAX_ITEMS_PER_JOB:
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def mark_targets() -> tuple[QuizSpec, dict[UUID, DraftStatus]]:
        with database.SessionLocal.begin() as session:
            job = session.scalar(
                select(QuizJob)
                .where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
                .with_for_update()
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                raise AppError(409)
            # Refuse an unreadable spec before any draft changes status.
            spec = _parse_job_spec(dict(job.spec_json))
            drafts = session.scalars(
                select(QuizItemDraft)
                .where(QuizItemDraft.quiz_job_id == job_id)
                .with_for_update()
            ).all()
            in_cell = [
                draft
                for draft in drafts
                if (
                    isinstance(draft.slot_meta_json, dict)
                    and draft.slot_meta_json.get("row_index") == row_index
                )
                or draft.slot_id.startswith(f"r{row_index}-")
            ]
            if not in_cell:
                raise AppError(404)
            targets = sorted(
                (draft for draft in in_cell if draft.status not in _REVIEWED_OR_EXPORTED),
                key=_slot_order,
            )
            if not targets:
                raise AppError(409)
            previous = {draft.id: DraftStatus(draft.status) for draft in targets}
            for draft in targets:
                draft.status = DraftStatus.REGENERATE
            return spec, previous

    spec, previous = await run_in_threadpool(mark_targets)

    def restore(draft_ids: list[UUID]) -> None:
        with database.SessionLocal.begin() as session:
            for draft_id in draft_ids:
                session.execute(
                    update(QuizItemDraft)
                    .where(
                        QuizItemDraft.id == draft_id,
                        QuizItemDraft.quiz_job_id == job_id,
                        QuizItemDraft.status == DraftStatus.REGENERATE,
                    )
                    .values(status=previous[draft_id])
                )

    settled: set[UUID] = set()
    try:
        scoped_grants = _scoped_grants(scope, spec)
        canonical_records = await ensure_canonical_cache(
            database,
            runtime,
            document,
            scoped_grants,
            correlation_id,
            require_encoder=False,
        )
        page_figures = await ensure_page_figures(
            runtime,
            document,
            scoped_grants,
            correlation_id,
            canonical_records=canonical_records,
        )
        try:
            scoped = await runtime.executor.run(
                *(
                    (load_quiz_units, database, runtime, scope, spec, canonical_records, page_figures)
                    if page_figures
                    else (load_quiz_units, database, runtime, scope, spec, canonical_records)
                )
            )
        except (GenerationUnavailable, SchedulerBusy):
            raise AppError(503) from None
        # Regenerate in parallel up to the LLM slot count, but keep half of the shared
        # executor free so tutor turns are still admitted while a cell regenerates.
        settings = runtime.settings
        parallel = asyncio.Semaphore(
            max(1, min(settings.effective_llm_slots, settings.ai_rag_workers // 2))
        )

        sync_deadline = time.monotonic() + float(
            getattr(runtime.settings, "ai_sync_quiz_deadline_seconds", 90.0)
        )

        async def regenerate_one(draft_id: UUID) -> dict:
            async with parallel:
                target = await run_in_threadpool(
                    _load_regenerate_target, database, scope, draft_id, user=user
                )
                try:
                    def run_one() -> dict:
                        with deadline_scope(sync_deadline):
                            return _regenerate_in_thread(
                                runtime,
                                database,
                                scope,
                                spec,
                                canonical_records,
                                target,
                                draft_id,
                                clean_instruction,
                                scoped,
                            )

                    return await runtime.executor.run(run_one)
                except (DeadlineExceeded, GenerationUnavailable, SchedulerBusy):
                    raise AppError(503) from None

        outcomes = await asyncio.gather(
            *(regenerate_one(draft_id) for draft_id in previous), return_exceptions=True
        )
        for outcome in outcomes:
            # Bugs and cancellation propagate; AppErrors (busy model, changed grants) are per draft.
            if isinstance(outcome, BaseException) and not isinstance(outcome, AppError):
                raise outcome
        errors = [outcome for outcome in outcomes if isinstance(outcome, AppError)]
        current = await _teacher_grants(core, document, user, class_id, correlation_id)
        _verify_grants_still_current(scoped, current)
        regenerated: list[dict] = []
        for draft_id, outcome in zip(previous, outcomes, strict=True):
            if not isinstance(outcome, dict):
                continue
            try:
                view = await run_in_threadpool(
                    _persist_regenerated, database, current, draft_id, outcome
                )
            except AppError as exc:
                errors.append(exc)
                continue
            settled.add(draft_id)
            regenerated.append(view)
        if not regenerated:
            raise errors[0]
        return regenerated
    finally:
        unsettled = [draft_id for draft_id in previous if draft_id not in settled]
        if unsettled:
            # Shielded: a client disconnect must not leave the drafts in REGENERATE.
            with suppress(SQLAlchemyError):
                await asyncio.shield(run_in_threadpool(restore, unsettled))


_PAPER_READY = frozenset({DraftStatus.ACCEPTED, DraftStatus.EDITED_ACCEPTED, DraftStatus.EXPORTED})
# Learning's ExamPaperItemImport forbids any other key.
_EXAM_ITEM_FIELDS = frozenset(
    {
        "idempotency_key",
        "item",
        "level",
        "generated_by",
        "edited_after_generation",
        "provenance",
        "sources",
        "section_key",
        "group_id",
        "cognitive_level",
        "topic",
        "topic_path",
        "points",
        "answer_format",
        "lock_option_order",
    }
)
_SECTION_ITEM_TYPES = frozenset(
    {"single_choice", "multiple_choice", "true_false", "short_answer", "short_essay", "mixed"}
)
_EXAM_FORMATS = frozenset({"STANDARD", "THPT_2025", "HYBRID"})
_TARGET_KINDS = frozenset({"ASSESSMENT", "PRACTICE"})
_SECTION_TITLES: dict[str, str] = {
    part.section_key: part.title for preset in THPT_PRESETS.values() for part in preset.sections
}


def _paper_item_type(item_type: object) -> str:
    value = "true_false" if item_type == "true_false_4" else str(item_type or "")
    return value if value in _SECTION_ITEM_TYPES else "mixed"


def _positive_points(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < float(value) <= 9999.99 else None


def _section_label(section: object) -> tuple[str, str]:
    """(topic, topic_path) for a matrix row section."""
    if isinstance(section, (tuple, list)):
        parts = [str(part).strip() for part in section if str(part).strip()]
        return (parts[-1] if parts else "")[:200], " > ".join(parts)[:255]
    text = str(section or "").strip()
    return text[:200], text[:255]


def _section_config(entry: object) -> dict | None:
    """One ExamSectionConfig-compatible section (``key``, not ``section_key``)."""
    if not isinstance(entry, dict):
        return None
    key = entry.get("key") or entry.get("section_key")
    if not isinstance(key, str) or not 1 <= len(key.strip()) <= 32:
        return None
    key = key.strip()
    title = entry.get("title")
    title = title.strip() if isinstance(title, str) and title.strip() else _SECTION_TITLES.get(key)
    config: dict = {
        "key": key,
        "title": (title or key)[:255],
        "item_type": _paper_item_type(entry.get("item_type") or entry.get("ai_item_type")),
    }
    if isinstance(entry.get("instruction"), str) and entry["instruction"].strip():
        config["instruction"] = entry["instruction"].strip()[:1000]
    if (points := _positive_points(entry.get("points_per_item"))) is not None:
        config["points_per_item"] = points
    for flag in ("shuffle_items", "shuffle_options"):
        if isinstance(entry.get(flag), bool):
            config[flag] = entry[flag]
    return config


def _derived_sections(items: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for entry in items:
        grouped.setdefault(entry["section_key"], []).append(entry)
    sections: list[dict] = []
    for key, entries in grouped.items():
        types = {_paper_item_type(entry["item"].get("type")) for entry in entries}
        item_type = types.pop() if len(types) == 1 else "mixed"
        points = {entry["points"] for entry in entries}
        config: dict = {
            "key": key,
            "title": _SECTION_TITLES.get(key, key)[:255],
            "item_type": item_type,
            "shuffle_items": item_type != "short_essay",
            "shuffle_options": item_type in {"single_choice", "multiple_choice", "mixed"},
        }
        if len(points) == 1:
            config["points_per_item"] = points.pop()
        sections.append(config)
    return sections


def _paper_sections(blueprint: dict, items: list[dict]) -> list[dict]:
    sections: list[dict] = []
    seen: set[str] = set()
    raw = blueprint.get("sections")
    for entry in raw if isinstance(raw, list) else []:
        config = _section_config(entry)
        if config is not None and config["key"] not in seen:
            seen.add(config["key"])
            sections.append(config)
    # Every exported item must land in a declared part.
    for config in _derived_sections(items):
        if config["key"] not in seen:
            seen.add(config["key"])
            sections.append(config)
    return sections[:10]


def _derived_matrix_snapshot(items: list[dict]) -> list[dict]:
    rows: dict[tuple[str, str, str], dict] = {}
    for entry in items:
        level = entry.get("cognitive_level")
        if level not in _FACT_LEVELS:
            continue
        topic = entry.get("topic") or "Nội dung tài liệu"
        key = (topic, entry["section_key"], level)
        row = rows.setdefault(
            key,
            {
                "topic": topic[:255],
                "section_key": entry["section_key"],
                "cognitive_level": level,
                "count": 0,
                "points": 0.0,
            },
        )
        row["count"] += 1
        row["points"] = round(row["points"] + entry["points"], 2)
    return list(rows.values())[:200]


def _exam_item_payload(
    draft: QuizItemDraft, scope: GrantSnapshot, spec: QuizSpec | None, fallback_topic: str
) -> dict:
    base = _export_payload_for_draft(draft, scope)
    entry = {key: value for key, value in base.items() if key in _EXAM_ITEM_FIELDS}
    meta = draft.slot_meta_json if isinstance(draft.slot_meta_json, dict) else {}
    item_type = meta.get("type") or (draft.item_json or {}).get("type")
    layout = _draft_layout(spec, draft.slot_id, meta, item_type)
    row = _matrix_row(spec, layout.get("row_index"))
    topic, topic_path = _section_label(row.section) if row is not None else ("", "")
    entry.update(
        section_key=layout["section_key"][:32],
        cognitive_level=draft.level if draft.level in _FACT_LEVELS else None,
        points=layout.get("points", 1.0),
        answer_format=layout.get("answer_format"),
        topic=topic or fallback_topic[:200],
        topic_path=topic_path,
        lock_option_order=False,
    )
    return entry


def _draft_form_index(draft: QuizItemDraft) -> int:
    meta = draft.slot_meta_json if isinstance(draft.slot_meta_json, dict) else {}
    try:
        return int(meta.get("form_index") or 1)
    except (TypeError, ValueError):
        return 1


async def export_exam_paper(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    class_id: UUID,
    job_id: UUID,
    *,
    target_kind: str = "ASSESSMENT",
    title: str | None = None,
    topic: str | None = None,
    code: str = "",
    paper_header: dict | None = None,
    duration_minutes: int | None = None,
    form_index: int | None = None,
    draft_ids: list[UUID] | None = None,
    idempotency_key: UUID | None = None,
    correlation_id: str,
) -> ExamPaperImportReceipt:
    """Send teacher-approved drafts of one job to Learning as a single exam paper (D1)."""
    if (
        target_kind not in _TARGET_KINDS
        or not isinstance(code, str)
        or len(code) > 64
        or (paper_header is not None and not isinstance(paper_header, dict))
        or (
            duration_minutes is not None
            and (type(duration_minutes) is not int or not 0 < duration_minutes <= 525600)
        )
        or (
            form_index is not None
            and (type(form_index) is not int or not 1 <= form_index <= 20)
        )
        or (draft_ids is not None and not 1 <= len(draft_ids) <= MAX_ITEMS_PER_JOB)
    ):
        raise AppError(422)
    scope = await _teacher_grants(core, document, user, class_id, correlation_id)

    def prepare() -> tuple[dict, list[UUID]]:
        with database.SessionLocal() as session:
            job = session.scalar(
                select(QuizJob).where(
                    QuizJob.id == job_id,
                    QuizJob.school_id == scope.school_id,
                    QuizJob.class_id == class_id,
                )
            )
            if job is None:
                raise AppError(404)
            _require_job_access(job, user, scope)
            drafts = session.scalars(
                select(QuizItemDraft).where(QuizItemDraft.quiz_job_id == job_id)
            ).all()
            if draft_ids is not None:
                by_id = {draft.id: draft for draft in drafts}
                wanted = list(dict.fromkeys(draft_ids))
                if any(draft_id not in by_id for draft_id in wanted):
                    raise AppError(404)
                selected = [by_id[draft_id] for draft_id in wanted]
                # Rule D1: only drafts a teacher approved may leave the AI service.
                if not selected or any(draft.status not in _PAPER_READY for draft in selected):
                    raise AppError(422)
                selected_forms = sorted({_draft_form_index(draft) for draft in selected})
                if len(selected_forms) > 1:
                    raise AppError(
                        422,
                        code="MIXED_PARALLEL_FORMS",
                        message="Không thể xuất gộp câu hỏi từ nhiều đề song song khác nhau.",
                    )
                if form_index is not None and selected_forms and selected_forms[0] != form_index:
                    raise AppError(
                        422,
                        code="FORM_INDEX_MISMATCH",
                        message="Danh sách câu hỏi được chọn không khớp với mã đề (form_index) yêu cầu.",
                    )
            else:
                ready = [draft for draft in drafts if draft.status in _PAPER_READY]
                if not ready:
                    raise AppError(422)
                available_forms = sorted({_draft_form_index(draft) for draft in ready})
                if form_index is not None:
                    selected = [draft for draft in ready if _draft_form_index(draft) == form_index]
                    if not selected:
                        raise AppError(
                            422,
                            code="FORM_INDEX_EMPTY",
                            message="Không có câu hỏi đã duyệt nào thuộc mã đề (form_index) đã chọn.",
                        )
                elif len(available_forms) > 1:
                    raise AppError(
                        422,
                        code="FORM_INDEX_REQUIRED",
                        message="Phiên sinh câu hỏi có nhiều đề song song; vui lòng chọn mã đề (form_index) cần xuất.",
                    )
                else:
                    selected = ready
            if len(selected) > 100:
                raise AppError(422)
            selected.sort(key=_slot_order)
            # Rules B6/B7: every cited source must still be granted to this class (fail closed).
            for draft in selected:
                _verify_item_sources(draft.item_json, scope)
            try:
                spec = parse_quiz_spec(job.spec_json)
            except ValueError:
                spec = None
            blueprint = job.blueprint_json if isinstance(job.blueprint_json, dict) else {}
            preset = THPT_PRESETS.get(str(blueprint.get("preset_id") or ""))
            explicit_topic = (topic or "").strip()
            paper_topic = explicit_topic or str(blueprint.get("topic") or "").strip()
            items = [_exam_item_payload(draft, scope, spec, paper_topic) for draft in selected]
            exam_format = blueprint.get("exam_format")
            if exam_format not in _EXAM_FORMATS:
                exam_format = (
                    preset.exam_format
                    if preset is not None
                    else "THPT_2025" if job.job_mode == "THPT_EXAM" else "STANDARD"
                )
            duration = duration_minutes
            if duration is None:
                raw_duration = blueprint.get("duration_minutes")
                duration = (
                    raw_duration
                    if type(raw_duration) is int and 0 < raw_duration <= 525600
                    else preset.duration_minutes if preset is not None else 50
                )
            header = paper_header
            if header is None and isinstance(blueprint.get("paper_header"), dict):
                header = blueprint["paper_header"]
            paper_title = (title or "").strip() or str(blueprint.get("title") or "").strip()
            if not paper_title:
                paper_title = preset.label if preset is not None else "Đề kiểm tra"
            question_groups = blueprint.get("question_groups")
            matrix_snapshot = blueprint.get("matrix_snapshot")
            scoring_rules = blueprint.get("scoring_rules")
            if not isinstance(scoring_rules, dict):
                scoring_rules = (
                    dict(preset.scoring_rules)
                    if preset is not None
                    else {"true_false_mode": "tiered_2025"}
                )
            reviewer_ids = {draft.reviewer_id for draft in selected if draft.reviewer_id is not None}
            if not reviewer_ids:
                raise AppError(409)
            paper_approved_by = next(iter(reviewer_ids)) if len(reviewer_ids) == 1 else user.id
            paper = {
                "approved_by": str(paper_approved_by),
                "target_kind": target_kind,
                "title": paper_title[:255],
                "topic": paper_topic[:200],
                "code": code.strip(),
                "exam_format": exam_format,
                "paper_header": header,
                "sections": _paper_sections(blueprint, items),
                "question_groups": [
                    group for group in question_groups if isinstance(group, dict)
                ][:50]
                if isinstance(question_groups, list)
                else [],
                "matrix_snapshot": [
                    row for row in matrix_snapshot if isinstance(row, dict)
                ][:200]
                if isinstance(matrix_snapshot, list)
                else _derived_matrix_snapshot(items),
                "scoring_rules": scoring_rules,
                "duration_minutes": duration,
                "items": items,
            }
            return _json_safe(paper) or {}, [draft.id for draft in selected]

    paper, selected_ids = await run_in_threadpool(prepare)
    if idempotency_key is None:
        # Same approved content -> same key, so a retried export replays Learning's receipt.
        digest = hashlib.sha256(
            json.dumps(paper, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        idempotency_key = uuid5(NAMESPACE_URL, f"ai-exam-paper:{class_id}:{job_id}:{digest}")
    receipt = await learning.export_exam_paper(
        class_id, scope.school_id, idempotency_key, paper, correlation_id
    )
    if receipt.target_kind != target_kind or len(receipt.learning_item_ids) != len(selected_ids):
        raise AppError(503)

    def finish() -> None:
        with database.SessionLocal.begin() as session:
            rows = {
                draft.id: draft
                for draft in session.scalars(
                    select(QuizItemDraft)
                    .where(
                        QuizItemDraft.quiz_job_id == job_id,
                        QuizItemDraft.id.in_(selected_ids),
                    )
                    .with_for_update()
                ).all()
            }
            for draft_id, learning_item_id in zip(
                selected_ids, receipt.learning_item_ids, strict=True
            ):
                draft = rows.get(draft_id)
                if draft is None or draft.status not in _PAPER_READY:
                    continue
                if draft.status == DraftStatus.EXPORTED and draft.learning_item_id is not None:
                    # Already in the class bank: keep that link; the paper copy is in the receipt.
                    continue
                draft.status = DraftStatus.EXPORTED
                draft.learning_item_id = learning_item_id

    await run_in_threadpool(finish)
    return receipt
