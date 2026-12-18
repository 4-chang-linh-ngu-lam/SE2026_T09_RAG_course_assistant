import asyncio
import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.render import mask_revoked
from rag.generation.tasks.qa.step import StepSession
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.common.class_access import require_active_teacher
from app.common.db import Database
from app.common.errors import AppError
from app.integrations.core_client import ClassAction, CoreClient, CurrentUser
from app.integrations.document_client import DocumentPort, GrantSnapshot
from app.integrations.learning_client import LearningPort
from app.modules.tutor.media import drop_unreadable_media
from app.modules.tutor.models import (
    Conversation,
    Message,
    MessageRole,
    MessageStatus,
    TutorConfigRow,
    TutorMode,
)
from app.modules.tutor.routing import _is_concrete_exercise
from app.runtime.rag_runtime import CancelRegistry


class HistoryMessage(BaseModel):
    id: UUID
    role: MessageRole
    mode: TutorMode
    status: MessageStatus
    content: str | None
    rendered: dict | None
    created_at: datetime


class ConversationSummary(BaseModel):
    id: UUID
    class_id: UUID
    title: str
    default_mode: TutorMode
    updated_at: datetime


async def owned_conversation(
    database: Database, user: CurrentUser, conversation_id: UUID
) -> Conversation:
    def read() -> Conversation:
        with database.SessionLocal() as session:
            return find_owned_conversation(session, conversation_id, user)

    return await run_in_threadpool(read)


async def list_conversations(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
    *,
    limit: int,
) -> list[ConversationSummary]:
    if "STUDENT" not in user.roles or user.school_id is None:
        raise AppError(404)
    allowed = await core.check_access(class_id, user, ClassAction.READ_OWN_HISTORY, correlation_id)
    if not allowed.allowed:
        raise AppError(404)

    def read() -> list[ConversationSummary]:
        with database.SessionLocal() as session:
            rows = session.scalars(
                select(Conversation)
                .where(
                    Conversation.user_id == user.id,
                    Conversation.school_id == user.school_id,
                    Conversation.class_id == class_id,
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
                .limit(limit)
            )
            return [ConversationSummary.model_validate(row, from_attributes=True) for row in rows]

    return await run_in_threadpool(read)


async def load_tutor_config(
    database: Database,
    class_id: UUID,
    school_id: UUID,
) -> tuple[TutorConfig, int | None]:
    def read() -> tuple[TutorConfig, int | None]:
        with database.SessionLocal() as session:
            row = session.scalar(
                select(TutorConfigRow).where(
                    TutorConfigRow.class_id == class_id,
                    TutorConfigRow.school_id == school_id,
                )
            )
            defaults = TutorConfig()
            if row is None:
                return defaults, None
            policy = TutorConfig.from_mapping(
                {name: getattr(row, name) for name in defaults.to_dict()}
            )
            return policy, row.version

    return await run_in_threadpool(read)


async def authorize_new_turn(
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    class_id: UUID,
    correlation_id: str,
) -> GrantSnapshot:
    if "STUDENT" not in user.roles or user.school_id is None:
        raise AppError(403)
    access_res, learning_res, grants_res = await asyncio.gather(
        core.check_access(class_id, user, ClassAction.USE_AI_TUTOR, correlation_id),
        learning.require_tutor_available(
            user.id, class_id, correlation_id, school_id=user.school_id
        ),
        document.active_grants(class_id, user.school_id, correlation_id),
        return_exceptions=True,
    )
    # Fail closed in strict precedence order: class access -> learning lock -> document grants.
    if isinstance(access_res, BaseException):
        raise access_res
    if not access_res.allowed or access_res.class_status != "ACTIVE":
        raise AppError(403)
    if isinstance(learning_res, BaseException):
        raise learning_res
    if isinstance(grants_res, BaseException):
        raise grants_res
    return grants_res


async def create_conversation(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    user: CurrentUser,
    class_id: UUID,
    title: str,
    mode: TutorMode,
    correlation_id: str,
) -> UUID:
    if not 1 <= len(title.strip()) <= 200:
        raise AppError(422)
    scope = await authorize_new_turn(core, document, learning, user, class_id, correlation_id)

    def persist() -> UUID:
        with database.SessionLocal.begin() as session:
            conversation = Conversation(
                user_id=user.id,
                class_id=class_id,
                school_id=scope.school_id,
                title=title.strip(),
                default_mode=mode,
            )
            session.add(conversation)
            session.flush()
            return conversation.id

    return await run_in_threadpool(persist)


async def rename_conversation(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    conversation_id: UUID,
    title: str,
    correlation_id: str,
) -> ConversationSummary:
    cleaned = title.strip()
    if not 1 <= len(cleaned) <= 200:
        raise AppError(422)
    conversation = await owned_conversation(database, user, conversation_id)
    await require_history_owner(core, user, conversation, correlation_id)

    def persist() -> ConversationSummary:
        with database.SessionLocal.begin() as session:
            row = find_owned_conversation(session, conversation_id, user)
            row.title = cleaned
            session.flush()
            session.refresh(row)
            return ConversationSummary.model_validate(row, from_attributes=True)

    return await run_in_threadpool(persist)


async def delete_conversation(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    conversation_id: UUID,
    correlation_id: str,
    cancellations: CancelRegistry,
) -> bool:
    conversation = await owned_conversation(database, user, conversation_id)
    await require_history_owner(core, user, conversation, correlation_id)

    def remove() -> tuple[bool, list[UUID]]:
        with database.SessionLocal.begin() as session:
            row = find_owned_conversation(session, conversation_id, user)
            streaming_ids = list(
                session.scalars(
                    select(Message.id).where(
                        Message.conversation_id == row.id,
                        Message.status == MessageStatus.STREAMING,
                    )
                )
            )
            session.delete(row)
            return True, streaming_ids

    deleted, streaming_ids = await run_in_threadpool(remove)
    for msg_id in streaming_ids:
        cancellations.cancel(msg_id)
    return deleted


def find_owned_conversation(
    session: Session, conversation_id: UUID, user: CurrentUser
) -> Conversation:
    conversation = session.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
            Conversation.school_id == user.school_id,
        )
    )
    if conversation is None:
        raise AppError(404)
    return conversation


async def require_history_owner(
    core: CoreClient, user: CurrentUser, conversation: Conversation, correlation_id: str
) -> None:
    if (
        user.id != conversation.user_id
        or user.school_id != conversation.school_id
        or "STUDENT" not in user.roles
    ):
        raise AppError(404)
    access = await core.check_access(
        conversation.class_id, user, ClassAction.READ_OWN_HISTORY, correlation_id
    )
    if not access.allowed:
        raise AppError(404)


async def history_sources(
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    conversation: Conversation,
    correlation_id: str,
) -> frozenset[str]:
    if (
        user.id != conversation.user_id
        or user.school_id != conversation.school_id
        or "STUDENT" not in user.roles
    ):
        raise AppError(404)
    access, scope = await asyncio.gather(
        core.check_access(
            conversation.class_id, user, ClassAction.READ_OWN_HISTORY, correlation_id
        ),
        core.check_access(
            conversation.class_id, user, ClassAction.READ_DOCUMENT_SOURCE, correlation_id
        ),
    )
    if not access.allowed:
        raise AppError(404)
    if not scope.allowed:
        return frozenset()
    try:
        snapshot = await document.active_grants(
            conversation.class_id, conversation.school_id, correlation_id
        )
        return snapshot.source_ids
    except AppError as exc:
        if exc.status_code != 503:
            raise
        # The owner can still read their personal history with all sources hidden.
        return frozenset()


def project_history_message(message: Message, source_ids: frozenset[str]) -> HistoryMessage:
    rendered = None
    if message.role == MessageRole.ASSISTANT and message.rendered_payload_json is not None:
        rendered = mask_revoked(message.rendered_payload_json, source_ids)
        required_sources = frozenset(rendered.pop("_required_sources", ()))
        if not required_sources <= source_ids:
            rendered = {
                "status": "source_access_revoked",
                "claims": [],
                "missing_parts": [],
                "notice": "Nội dung đã được ẩn do quyền truy cập nguồn thay đổi.",
            }
        else:
            masked = False
            for claim in rendered["claims"]:
                citations = claim["citations"]
                if (claim["basis"] == "source" and not citations) or any(
                    citation.get("masked") for citation in citations
                ):
                    claim["text"] = "Nội dung đã được ẩn do quyền truy cập nguồn thay đổi."
                    masked = True
            if masked:
                rendered["missing_parts"] = []
                rendered.pop("media", None)
            else:
                drop_unreadable_media(rendered, source_ids)
    return HistoryMessage(
        id=message.id,
        role=message.role,
        mode=message.mode,
        status=message.status,
        content=message.content if message.role == MessageRole.USER else None,
        rendered=rendered,
        created_at=message.created_at,
    )


async def read_conversation_messages(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    user: CurrentUser,
    conversation_id: UUID,
    correlation_id: str,
    *,
    learning: LearningPort | None = None,
    limit: int = 50,
) -> list[HistoryMessage]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise AppError(422)

    conversation = await owned_conversation(database, user, conversation_id)
    if "STUDENT" in user.roles:
        if learning is None or user.school_id is None:
            raise AppError(503)
        try:
            await learning.require_tutor_available(
                user.id,
                conversation.class_id,
                correlation_id,
                school_id=conversation.school_id,
            )
        except AppError as error:
            if error.code == "ASSESSMENT_LOCK_ACTIVE":
                return []
            raise
    source_ids = await history_sources(core, document, user, conversation, correlation_id)

    def read() -> list[HistoryMessage]:
        with database.SessionLocal() as session:
            messages = session.scalars(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(limit)
            ).all()
            return [project_history_message(message, source_ids) for message in reversed(messages)]

    return await run_in_threadpool(read)


def sse_message(message: HistoryMessage) -> bytes:
    return f"event: message\ndata: {message.model_dump_json()}\n\n".encode()


def read_step_session(conversation: Conversation) -> StepSession | None:
    data = conversation.step_session_json
    return StepSession.from_dict(data) if data is not None else None


def save_step_session(conversation: Conversation, step: StepSession | None) -> None:
    conversation.step_session_json = step.to_dict() if step is not None else None


def step_session_sources_allowed(
    step: StepSession | None, allowed_source_ids: frozenset[str]
) -> bool:
    if step is None:
        return False
    planned_sources = step.plan.get("_ai_sources")
    return isinstance(planned_sources, list) and set(planned_sources) <= allowed_source_ids


def store_tutor_config(
    session: Session,
    *,
    class_id: UUID,
    school_id: UUID,
    editor_id: UUID,
    config: TutorConfig,
    expected_version: int | None,
) -> int:
    values = config.to_dict()
    if expected_version is None:
        statement = (
            insert(TutorConfigRow)
            .values(class_id=class_id, school_id=school_id, updated_by=editor_id, **values)
            .on_conflict_do_nothing(index_elements=[TutorConfigRow.class_id])
        )
    else:
        statement = (
            update(TutorConfigRow)
            .where(
                TutorConfigRow.class_id == class_id,
                TutorConfigRow.school_id == school_id,
                TutorConfigRow.version == expected_version,
            )
            .values(version=TutorConfigRow.version + 1, updated_by=editor_id, **values)
        )
    version = session.scalar(statement.returning(TutorConfigRow.version))
    if version is None:
        raise AppError(409)
    return version


async def update_tutor_config(
    database: Database,
    core: CoreClient,
    user: CurrentUser,
    class_id: UUID,
    config: TutorConfig,
    expected_version: int | None,
    correlation_id: str,
) -> int:
    access = await require_active_teacher(core, user, class_id, correlation_id)

    def persist() -> int:
        with database.SessionLocal.begin() as session:
            return store_tutor_config(
                session,
                class_id=class_id,
                school_id=access.school_id,
                editor_id=user.id,
                config=config,
                expected_version=expected_version,
            )

    return await run_in_threadpool(persist)


def set_message_terminal_status(
    session: Session,
    conversation_id: UUID,
    message_id: UUID,
    status: MessageStatus,
    *,
    rendered: dict | None = None,
    content: str | None = None,
    knowledge_type: str | None = None,
    step_number: int | None = None,
    total_steps: int | None = None,
) -> bool:
    if status == MessageStatus.STREAMING:
        raise ValueError("Terminal status required")
    result = session.execute(
        update(Message)
        .where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.role == MessageRole.ASSISTANT,
            Message.status == MessageStatus.STREAMING,
        )
        .values(
            status=status,
            rendered_payload_json=rendered,
            content=content,
            knowledge_type=knowledge_type,
            step_number=step_number,
            total_steps=total_steps,
        )
        .returning(Message.id)
    )
    return result.scalar_one_or_none() is not None


def extract_message_metadata(rendered: dict | None) -> tuple[str | None, int | None, int | None]:
    if not isinstance(rendered, dict):
        return None, None, None
    claims = rendered.get("claims") or []
    bases = {
        claim.get("basis")
        for claim in claims
        if isinstance(claim, dict) and claim.get("basis") in {"source", "general", "computed"}
    }
    knowledge_type = (
        "CLASS_SOURCE" if "source" in bases else "GENERAL_KNOWLEDGE" if "general" in bases else None
    )
    step = rendered.get("step")
    step_number = total_steps = None
    if isinstance(step, dict):
        sn, ts = step.get("step"), step.get("total_steps")
        if type(sn) is int and type(ts) is int and 1 <= sn <= ts:
            step_number, total_steps = sn, ts
    return knowledge_type, step_number, total_steps


_BARE_STEP_FEEDBACK = frozenset(
    {
        "Em đã trả lời đúng bước này.",
        "Câu trả lời chưa đúng. Em thử xem lại gợi ý nhé.",
        "Chưa thể kiểm tra câu trả lời lúc này.",
    }
)

_TRANSIENT_REFUSAL_REASONS = frozenset(
    {
        "deadline_exceeded",
        "generator_busy",
        "generator_unavailable",
        "judge_deadline_exceeded",
        "judge_unavailable",
    }
)


def _extract_history_sources(
    raw_rendered: object,
    projected_rendered: dict,
    source_ids: frozenset[str],
) -> set[str]:
    sources: set[str] = set()
    if isinstance(raw_rendered, dict):
        for sid in raw_rendered.get("_required_sources") or ():
            if isinstance(sid, str) and sid in source_ids:
                sources.add(sid)
    for claim in projected_rendered.get("claims") or ():
        if not isinstance(claim, dict):
            continue
        for cite in claim.get("citations") or ():
            if (
                isinstance(cite, dict)
                and not cite.get("masked")
                and isinstance(cite.get("source_id"), str)
                and cite["source_id"] in source_ids
            ):
                sources.add(cite["source_id"])
    for conflict in projected_rendered.get("conflicts") or ():
        if not isinstance(conflict, dict):
            continue
        for side in ("a", "b"):
            cite = conflict.get(side)
            if (
                isinstance(cite, dict)
                and not cite.get("masked")
                and isinstance(cite.get("source_id"), str)
                and cite["source_id"] in source_ids
            ):
                sources.add(cite["source_id"])
    return sources


def build_condense_history_with_sources(
    session: Session,
    conversation_id: UUID,
    source_ids: frozenset[str],
    *,
    limit: int = 6,
    exclude_message_id: UUID | None = None,
    before_created_at: datetime | None = None,
) -> tuple[list[dict[str, str]], frozenset[str]]:
    filters = [
        Message.conversation_id == conversation_id,
        Message.status == MessageStatus.COMPLETED,
    ]
    if exclude_message_id is not None:
        filters.append(Message.id != exclude_message_id)
    if before_created_at is not None:
        filters.append(Message.created_at < before_created_at)
    rows = list(
        reversed(
            session.scalars(
                select(Message)
                .where(*filters)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(limit * 3)
            ).all()
        )
    )
    entries: list[tuple[dict[str, str], set[str]]] = []
    for row in rows:
        if row.role == MessageRole.USER:
            text = (row.content or "").strip()
            if text:
                entries.append(({"role": "user", "content": text}, set()))
            continue
        projected = project_history_message(row, source_ids)
        rendered = projected.rendered
        if not isinstance(rendered, dict) or rendered.get("status") == "source_access_revoked":
            continue
        if rendered.get("refusal_reason") in _TRANSIENT_REFUSAL_REASONS:
            if entries and entries[-1][0]["role"] == "user":
                entries.pop()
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
            continue
        texts = [text for text in raw_texts if text not in _BARE_STEP_FEEDBACK]
        if texts:
            msg_sources = _extract_history_sources(
                row.rendered_payload_json, rendered, source_ids
            )
            entries.append(({"role": "assistant", "content": "\n".join(texts)}, msg_sources))
        elif entries and entries[-1][0]["role"] == "user":
            # Drop the paired bare CHECK input when the assistant only echoed static boilerplate.
            entries.pop()
    kept = entries[-limit:]
    turns = [item[0] for item in kept]
    used_sources: set[str] = set()
    for _, srcs in kept:
        used_sources |= srcs
    return turns, frozenset(used_sources)


_PINNED_MULTI_PART_RE = re.compile(r"(?:^|\s)[a-d]\)\s+", re.IGNORECASE)
_PINNED_NUM_PROBLEM_RE = re.compile(r"\b(?:bài|câu)\s+\d+", re.IGNORECASE)


def is_pinned_problem_candidate(text: str) -> bool:
    """Return True when a student USER message looks like a pasted/multi-part problem."""
    clean = (text or "").strip()
    if not clean:
        return False
    if len(_PINNED_MULTI_PART_RE.findall(clean)) >= 2:
        return True
    if len(clean) >= 40 and _PINNED_NUM_PROBLEM_RE.search(clean):
        return True
    return len(clean) >= 25 and _is_concrete_exercise(clean)


def find_pinned_problem(
    session: Session,
    conversation_id: UUID,
    *,
    exclude_message_id: UUID | None = None,
    before_created_at: datetime | None = None,
    scan_limit: int = 40,
) -> dict[str, str] | None:
    """Find the most recent student-submitted problem in the conversation (USER turns only)."""
    filters = [
        Message.conversation_id == conversation_id,
        Message.role == MessageRole.USER,
        Message.status == MessageStatus.COMPLETED,
    ]
    if exclude_message_id is not None:
        filters.append(Message.id != exclude_message_id)
    if before_created_at is not None:
        filters.append(Message.created_at < before_created_at)
    rows = session.scalars(
        select(Message)
        .where(*filters)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(scan_limit)
    ).all()
    for row in rows:
        text = (row.content or "").strip()
        if is_pinned_problem_candidate(text):
            return {"message_id": str(row.id), "text": text[:1200]}
    return None


async def stop_turn(
    core: CoreClient,
    user: CurrentUser,
    conversation: Conversation,
    message_id: UUID,
    correlation_id: str,
    database: Database,
    cancellations: CancelRegistry,
) -> bool:
    await require_history_owner(core, user, conversation, correlation_id)
    conversation_id = conversation.id

    def persist_stop() -> bool:
        with database.SessionLocal.begin() as session:
            return set_message_terminal_status(
                session, conversation_id, message_id, MessageStatus.STOPPED
            )

    stopped = await run_in_threadpool(persist_stop)
    if stopped:
        cancellations.cancel(message_id)
    return stopped
