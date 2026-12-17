"""Provenance-bound asynchronous conversation memory compaction (K4/K6/O7 fail-closed)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from rag.generation.tasks.qa.compact import compact_memory
from rag.generation.tasks.qa.render import RECAP_LABEL
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.common.db import Database
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus
from app.modules.tutor.service import (
    _BARE_STEP_FEEDBACK,
    _TRANSIENT_REFUSAL_REASONS,
    project_history_message,
)
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime


def memory_is_valid(memory: object, allowed_source_ids: frozenset[str]) -> bool:
    """Return True only when memory is clean and every basis source is still authorized."""
    if not isinstance(memory, dict) or memory.get("dirty"):
        return False
    summary = memory.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return False
    basis = memory.get("basis_version_ids")
    if not isinstance(basis, list):
        return False
    if not all(isinstance(sid, str) and sid for sid in basis):
        return False
    return set(basis) <= allowed_source_ids


def _is_clean_empty_memory(memory: dict) -> bool:
    """Return True when memory represents an intentionally cleared post-revocation state."""
    return (
        memory.get("dirty") is False
        and isinstance(memory.get("summary"), str)
        and not memory["summary"].strip()
        and memory.get("basis_version_ids") == []
    )


def mark_memory_dirty(conversation: Conversation | None) -> None:
    """Flag conversation memory for background rebuild without resurrecting revoked state."""
    if conversation is None:
        return
    prev = dict(conversation.memory_state_json) if isinstance(conversation.memory_state_json, dict) else {}
    revision = int(prev.get("revision") or 0) + 1
    conversation.memory_state_json = {
        **prev,
        "dirty": True,
        "revision": revision,
    }


def read_valid_memory_or_mark_dirty(
    conversation: Conversation | None, allowed_source_ids: frozenset[str]
) -> dict | None:
    """Return memory only if all basis_version_ids remain granted; otherwise mark dirty and drop."""
    if conversation is None:
        return None
    memory = conversation.memory_state_json
    if not isinstance(memory, dict):
        return None
    if memory_is_valid(memory, allowed_source_ids):
        return dict(memory)
    if _is_clean_empty_memory(memory):
        return None
    if not memory.get("dirty"):
        mark_memory_dirty(conversation)
    return None


def maybe_schedule_compaction_on_finish(
    session: Session,
    conversation: Conversation | None,
    *,
    min_messages: int = 12,
    every_messages: int = 6,
) -> bool:
    """Mark conversation memory dirty when enough new completed messages have accumulated."""
    if conversation is None:
        return False
    total = int(
        session.scalar(
            select(func.count(Message.id)).where(
                Message.conversation_id == conversation.id,
                Message.status == MessageStatus.COMPLETED,
            )
        )
        or 0
    )
    if total < min_messages:
        return False
    prev = conversation.memory_state_json if isinstance(conversation.memory_state_json, dict) else {}
    compacted_count = int(prev.get("compacted_message_count") or 0)
    if (total - compacted_count) < every_messages:
        return False
    if not prev.get("dirty"):
        mark_memory_dirty(conversation)
    return True


def _extract_rendered_sources(rendered: dict, allowed_source_ids: frozenset[str]) -> set[str]:
    sources: set[str] = set()
    for claim in rendered.get("claims") or ():
        if not isinstance(claim, dict):
            continue
        for cite in claim.get("citations") or ():
            if (
                isinstance(cite, dict)
                and not cite.get("masked")
                and isinstance(cite.get("source_id"), str)
                and cite["source_id"] in allowed_source_ids
            ):
                sources.add(cite["source_id"])
    for conflict in rendered.get("conflicts") or ():
        if not isinstance(conflict, dict):
            continue
        for side in ("a", "b"):
            cite = conflict.get(side)
            if (
                isinstance(cite, dict)
                and not cite.get("masked")
                and isinstance(cite.get("source_id"), str)
                and cite["source_id"] in allowed_source_ids
            ):
                sources.add(cite["source_id"])
    return sources


def _project_rows(
    rows: list[Message], allowed_source_ids: frozenset[str]
) -> tuple[list[dict[str, str]], set[str]]:
    turns: list[dict[str, str]] = []
    basis_sources: set[str] = set()
    for row in rows:
        if row.role == MessageRole.USER:
            text = (row.content or "").strip()
            if text:
                turns.append({"role": "user", "content": text})
            continue
        projected = project_history_message(row, allowed_source_ids)
        rendered = projected.rendered
        if not isinstance(rendered, dict) or rendered.get("status") == "source_access_revoked":
            if turns and turns[-1]["role"] == "user":
                turns.pop()
            continue
        if rendered.get("refusal_reason") in _TRANSIENT_REFUSAL_REASONS:
            if turns and turns[-1]["role"] == "user":
                turns.pop()
            continue
        if rendered.get("status") == "insufficient_evidence":
            if turns and turns[-1]["role"] == "user":
                turns.pop()
            continue
        claims = rendered.get("claims") or ()
        if claims and all(
            isinstance(claim, dict) and claim.get("label") == RECAP_LABEL for claim in claims
        ):
            if turns and turns[-1]["role"] == "user":
                turns.pop()
            continue
        raw_texts = [
            claim["text"].strip()
            for claim in rendered.get("claims", [])
            if isinstance(claim, dict)
            and isinstance(claim.get("text"), str)
            and claim["text"].strip()
            and claim["text"] != "Nội dung đã được ẩn do quyền truy cập nguồn thay đổi."
        ]
        if not raw_texts:
            if turns and turns[-1]["role"] == "user":
                turns.pop()
            continue
        texts = [t for t in raw_texts if t not in _BARE_STEP_FEEDBACK]
        if texts:
            turns.append({"role": "assistant", "content": "\n".join(texts)})
            basis_sources |= _extract_rendered_sources(rendered, allowed_source_ids)
        elif turns and turns[-1]["role"] == "user":
            turns.pop()
    return turns, basis_sources


def _can_roll_from_previous(
    prev: object,
    allowed_source_ids: frozenset[str],
    total_completed: int,
) -> tuple[bool, UUID | None, list[str]]:
    """Allow incremental rolling compaction only when prior basis remains completely authorized."""
    if not isinstance(prev, dict):
        return False, None, []
    summary = prev.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return False, None, []
    prev_basis = prev.get("basis_version_ids")
    if not isinstance(prev_basis, list) or not all(
        isinstance(sid, str) and sid for sid in prev_basis
    ):
        return False, None, []
    if not (set(prev_basis) <= allowed_source_ids):
        return False, None, []
    if total_completed < int(prev.get("compacted_message_count") or 0):
        return False, None, []
    raw_id = prev.get("last_message_id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return False, None, []
    try:
        cursor_uuid = UUID(raw_id)
    except ValueError:
        return False, None, []
    return True, cursor_uuid, list(prev_basis)


def collect_compaction_snapshot(
    session: Session,
    conversation_id: UUID,
    allowed_source_ids: frozenset[str],
    *,
    limit: int = 80,
    cursor_message_id: UUID | None = None,
) -> tuple[list[dict[str, str]], list[str], int, UUID | None, bool]:
    """Collect masked turns and basis_version_ids strictly from currently authorized sources."""
    total_completed = int(
        session.scalar(
            select(func.count(Message.id)).where(
                Message.conversation_id == conversation_id,
                Message.status == MessageStatus.COMPLETED,
            )
        )
        or 0
    )
    if cursor_message_id is not None:
        cursor_row = session.get(Message, cursor_message_id)
        if (
            cursor_row is not None
            and cursor_row.conversation_id == conversation_id
            and cursor_row.status == MessageStatus.COMPLETED
        ):
            delta_desc = list(
                session.scalars(
                    select(Message)
                    .where(
                        Message.conversation_id == conversation_id,
                        Message.status == MessageStatus.COMPLETED,
                        or_(
                            Message.created_at > cursor_row.created_at,
                            and_(
                                Message.created_at == cursor_row.created_at,
                                Message.id > cursor_row.id,
                            ),
                        ),
                    )
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(limit)
                ).all()
            )
            delta_rows = list(reversed(delta_desc))
            turns, basis_sources = _project_rows(delta_rows, allowed_source_ids)
            last_id = delta_rows[-1].id if delta_rows else cursor_row.id
            return turns, sorted(basis_sources), total_completed, last_id, True

    head_limit = min(4, max(limit, 1))
    tail_limit = max(limit - head_limit, 4)
    head_rows = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.status == MessageStatus.COMPLETED,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(head_limit)
        ).all()
    )
    tail_rows_desc = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.status == MessageStatus.COMPLETED,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(tail_limit)
        ).all()
    )
    seen_ids = {row.id for row in head_rows}
    rows = [*head_rows, *(row for row in reversed(tail_rows_desc) if row.id not in seen_ids)]
    turns, basis_sources = _project_rows(rows, allowed_source_ids)
    last_id = rows[-1].id if rows else None
    return turns, sorted(basis_sources), total_completed, last_id, False


def compact_conversation_with_scope(
    database: Database,
    runtime: RagRuntime,
    conversation_id: UUID,
    allowed_source_ids: frozenset[str],
    *,
    max_turns: int = 80,
    recheck_allowed_source_ids: Callable[[], frozenset[str] | None] | None = None,
) -> bool:
    """Compact conversation memory incrementally or rebuild from scratch on revocation."""
    with database.SessionLocal() as session:
        conv = session.get(Conversation, conversation_id)
        if conv is None:
            return False
        prev = dict(conv.memory_state_json) if isinstance(conv.memory_state_json, dict) else None
        prev_updated_at = prev.get("updated_at") if prev is not None else None
        snapshot_revision = int(prev.get("revision") or 0) if prev is not None else 0
        initial_total = int(
            session.scalar(
                select(func.count(Message.id)).where(
                    Message.conversation_id == conversation_id,
                    Message.status == MessageStatus.COMPLETED,
                )
            )
            or 0
        )
        can_roll, cursor_uuid, prev_basis = _can_roll_from_previous(
            prev, allowed_source_ids, initial_total
        )
        turns, new_basis, total_completed, last_msg_id, used_rolling = collect_compaction_snapshot(
            session,
            conversation_id,
            allowed_source_ids,
            limit=max_turns,
            cursor_message_id=cursor_uuid if can_roll else None,
        )

    pipeline = None
    if callable(getattr(runtime, "pipeline", None)):
        try:
            pipeline = runtime.pipeline()
        except Exception:  # noqa: BLE001 - worker compacts deterministically if LLM unavailable
            pipeline = None

    if used_rolling and prev is not None:
        mem_result = compact_memory(
            pipeline,
            turns,
            prior_summary=str(prev.get("summary") or ""),
            prior_key_concepts=list(prev.get("key_concepts") or ()),
            open_topic=str(prev.get("open_topic") or ""),
            wait_timeout=8.0,
        )
        final_basis = sorted(set(prev_basis) | set(new_basis))
    else:
        mem_result = compact_memory(
            pipeline,
            turns,
            prior_summary="",
            prior_key_concepts=(),
            open_topic="",
            wait_timeout=8.0,
        )
        final_basis = new_basis

    if recheck_allowed_source_ids is not None:
        current_allowed = recheck_allowed_source_ids()
        if current_allowed is None or not (set(final_basis) <= current_allowed):
            with database.SessionLocal.begin() as session:
                locked = session.get(Conversation, conversation_id, with_for_update=True)
                if locked is not None:
                    mark_memory_dirty(locked)
            return False

    with database.SessionLocal.begin() as session:
        locked = session.get(Conversation, conversation_id, with_for_update=True)
        if locked is None:
            return False
        locked_prev = (
            locked.memory_state_json if isinstance(locked.memory_state_json, dict) else {}
        )
        locked_revision = int(locked_prev.get("revision") or 0)
        if locked_revision != snapshot_revision:
            return False
        if (
            locked_prev.get("dirty") is False
            and int(locked_prev.get("compacted_message_count") or 0) >= total_completed
            and locked_prev.get("updated_at") != prev_updated_at
        ):
            return False
        current_total = int(
            session.scalar(
                select(func.count(Message.id)).where(
                    Message.conversation_id == conversation_id,
                    Message.status == MessageStatus.COMPLETED,
                )
            )
            or 0
        )
        still_dirty = current_total > total_completed
        locked.memory_state_json = {
            "version": 1,
            "summary": mem_result["summary"],
            "key_concepts": list(mem_result.get("key_concepts") or ()),
            "open_topic": mem_result.get("open_topic") or "",
            "compacted_message_count": total_completed,
            "last_message_id": str(last_msg_id) if last_msg_id is not None else None,
            "basis_version_ids": final_basis,
            "dirty": still_dirty,
            "revision": snapshot_revision + 1,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        save_provenance(session, mem_result.get("provenance") or ())
    return True
