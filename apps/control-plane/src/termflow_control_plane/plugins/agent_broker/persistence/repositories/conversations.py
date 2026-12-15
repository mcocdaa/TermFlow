"""Agent conversation, backend ref, run, message, and canonical event repositories."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import and_, delete, exists, func, insert, literal, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.plugins.agent_broker.persistence.models import (
    MAX_AGENT_EVENT_PAYLOAD_BYTES,
    MAX_AGENT_MESSAGE_BODY_BYTES,
    AgentConversation,
    AgentEvent,
    AgentMessage,
    AgentRun,
    BackendConversationRef,
)

from .common import (
    AGENT_ASSEMBLY_CHECKPOINT_RETENTION,
    AGENT_FINAL_TIMELINE_RETENTION,
    AGENT_TERMINAL_RETENTION,
)


class AgentConversationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        title: str | None = None,
        status: str = "active",
        write_policy: str = "manual",
    ) -> AgentConversation:
        async with self._sessions() as session:
            conversation = AgentConversation(
                binding_id=binding_id,
                title=title,
                status=status,
                write_policy=write_policy,
            )
            session.add(conversation)
            await session.commit()
            return conversation

    async def get_by_id(self, conversation_id: UUID) -> AgentConversation | None:
        async with self._sessions() as session:
            return await session.get(AgentConversation, conversation_id)

    async def list_for_binding(
        self,
        binding_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentConversation]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentConversation)
                .where(AgentConversation.binding_id == binding_id)
                .order_by(AgentConversation.created_at)
                .limit(limit)
                .offset(offset)
            )
            return list(rows)

    async def rename(self, conversation_id: UUID, title: str) -> AgentConversation | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentConversation)
                .where(AgentConversation.id == conversation_id)
                .values(title=title, updated_at=observed_at)
                .returning(AgentConversation)
            )
            conversation = result.scalar_one_or_none()
            await session.commit()
            return conversation

    async def set_write_policy(
        self, conversation_id: UUID, write_policy: str
    ) -> AgentConversation | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentConversation)
                .where(AgentConversation.id == conversation_id)
                .values(write_policy=write_policy, updated_at=observed_at)
                .returning(AgentConversation)
            )
            conversation = result.scalar_one_or_none()
            await session.commit()
            return conversation

    async def delete(self, conversation_id: UUID) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                delete(AgentConversation)
                .where(AgentConversation.id == conversation_id)
                .returning(AgentConversation.id)
            )
            deleted = result.scalar_one_or_none() is not None
            await session.commit()
            return deleted


class AgentBackendConversationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        conversation_id: UUID,
        backend_kind: str,
        runtime_id: str,
        binding_capability_epoch: int,
        provider_ref: str,
        backend_version: str | None = None,
    ) -> BackendConversationRef:
        async with self._sessions() as session:
            ref = BackendConversationRef(
                conversation_id=conversation_id,
                backend_kind=backend_kind,
                backend_version=backend_version,
                runtime_id=runtime_id,
                binding_capability_epoch=binding_capability_epoch,
                provider_ref=provider_ref,
            )
            session.add(ref)
            await session.commit()
            return ref

    async def get_by_conversation(self, conversation_id: UUID) -> BackendConversationRef | None:
        async with self._sessions() as session:
            ref: BackendConversationRef | None = await session.scalar(
                select(BackendConversationRef).where(
                    BackendConversationRef.conversation_id == conversation_id
                )
            )
            return ref

    async def get_by_provider_ref(self, provider_ref: str) -> BackendConversationRef | None:
        async with self._sessions() as session:
            ref: BackendConversationRef | None = await session.scalar(
                select(BackendConversationRef).where(
                    BackendConversationRef.provider_ref == provider_ref
                )
            )
            return ref

    async def delete(self, conversation_id: UUID) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                delete(BackendConversationRef)
                .where(BackendConversationRef.conversation_id == conversation_id)
                .returning(BackendConversationRef.id)
            )
            deleted = result.scalar_one_or_none() is not None
            await session.commit()
            return deleted


class AgentRunRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        conversation_id: UUID,
        run_state: str = "queued",
        started_at: datetime | None = None,
        backend_run_id: str | None = None,
    ) -> AgentRun:
        observed_at = started_at or datetime.now(UTC)
        async with self._sessions() as session:
            run = AgentRun(
                conversation_id=conversation_id,
                run_state=run_state,
                started_at=observed_at,
                backend_run_id=backend_run_id,
            )
            session.add(run)
            await session.commit()
            return run

    async def get_by_id(self, run_id: UUID) -> AgentRun | None:
        async with self._sessions() as session:
            return await session.get(AgentRun, run_id)

    async def list_for_conversation(
        self,
        conversation_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentRun]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentRun)
                .where(AgentRun.conversation_id == conversation_id)
                .order_by(AgentRun.started_at.desc())
                .limit(limit)
                .offset(offset)
            )
            return list(rows)

    async def list_by_state(self, run_state: str) -> list[AgentRun]:
        """Return every run currently in one state, oldest first.

        Used by restart recovery to fence runs that were mid-flight when the
        process stopped (plan §17: B restarts).
        """
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentRun)
                .where(AgentRun.run_state == run_state)
                .order_by(AgentRun.started_at)
            )
            return list(rows)

    async def list_active_for_binding(self, binding_id: UUID) -> list[AgentRun]:
        """Return queued/running runs for one binding's conversations (M4.5 §5).

        The disconnect reconcile loop previously iterated
        ``AgentConversationRepository.list_for_binding`` (default limit 50),
        so an active run on the 51st+ conversation was never reconciled.
        This join is unbounded and binding-scoped instead.
        """
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentRun)
                .join(
                    AgentConversation,
                    AgentConversation.id == AgentRun.conversation_id,
                )
                .where(
                    AgentConversation.binding_id == binding_id,
                    AgentRun.run_state.in_(("queued", "running")),
                )
                .order_by(AgentRun.started_at)
            )
            return list(rows)

    async def purge_terminal(
        self,
        *,
        now: datetime | None = None,
        older_than: timedelta = AGENT_TERMINAL_RETENTION,
    ) -> int:
        """Delete terminal-state runs after the retention window (plan §15).

        ``completed``/``failed``/``cancelled``/``unknown`` runs are terminal;
        their rows are retained for the configured window and then removed by
        the startup purge sweep.
        """
        observed_at = now or datetime.now(UTC)
        cutoff = observed_at - older_than
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentRun).where(
                        AgentRun.run_state.in_(("completed", "failed", "cancelled", "unknown")),
                        AgentRun.completed_at <= cutoff,
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count

    async def set_state(
        self,
        run_id: UUID,
        new_state: str,
        *,
        expected_state: str | None = None,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> AgentRun | None:
        observed_at = now or datetime.now(UTC)
        conditions = [AgentRun.id == run_id]
        if expected_state is not None:
            conditions.append(AgentRun.run_state == expected_state)
        values: dict[str, object] = {"run_state": new_state}
        if new_state in ("completed", "failed", "cancelled", "unknown"):
            values["completed_at"] = observed_at
        if error_code is not None:
            values["error_code"] = error_code
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRun).where(*conditions).values(**values).returning(AgentRun)
            )
            run = result.scalar_one_or_none()
            await session.commit()
            return run

    async def set_backend_run_id(self, run_id: UUID, backend_run_id: str) -> AgentRun | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRun)
                .where(AgentRun.id == run_id)
                .values(backend_run_id=backend_run_id)
                .returning(AgentRun)
            )
            run = result.scalar_one_or_none()
            await session.commit()
            return run


class AgentMessageRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        conversation_id: UUID,
        role: str,
        kind: str,
        body_digest: str,
        run_id: UUID | None = None,
        is_final: bool = False,
        assembly_revision: int | None = None,
        body: str | None = None,
    ) -> AgentMessage:
        if body is not None:
            # Body bounds and digest invariant (M6b spec §6.6): storage and
            # hash are the same byte string, so the digest stays verifiable
            # and body/digest drift fails fast instead of silently rendering
            # the wrong historical user text.
            body_bytes = body.encode("utf-8")
            if len(body_bytes) > MAX_AGENT_MESSAGE_BODY_BYTES:
                raise ValueError(
                    f"message body must not exceed {MAX_AGENT_MESSAGE_BODY_BYTES} bytes (64 KiB)"
                )
            if hashlib.sha256(body_bytes).hexdigest() != body_digest:
                raise ValueError("body_digest must equal sha256(body) when a body is provided")
        observed_at = datetime.now(UTC)
        if assembly_revision is None:
            # Auto-assign the next revision atomically: the aggregate subquery
            # reads the conversation's current maximum inside the same statement
            # that inserts, so the revision is DB-assigned and monotonic per
            # conversation.
            source = (
                select(
                    literal(conversation_id),
                    literal(run_id),
                    literal(role),
                    literal(kind),
                    func.coalesce(func.max(AgentMessage.assembly_revision), 0) + 1,
                    literal(is_final),
                    literal(body_digest),
                    literal(body),
                    literal(observed_at),
                )
                .where(AgentMessage.conversation_id == conversation_id)
                .limit(1)
            )
        else:
            # Caller-supplied revision: a literal SELECT without a FROM clause
            # always yields exactly one row, including for an empty conversation.
            source = select(
                literal(conversation_id),
                literal(run_id),
                literal(role),
                literal(kind),
                literal(assembly_revision),
                literal(is_final),
                literal(body_digest),
                literal(body),
                literal(observed_at),
            )
        async with self._sessions() as session:
            result = await session.execute(
                insert(AgentMessage)
                .from_select(
                    [
                        AgentMessage.conversation_id,
                        AgentMessage.run_id,
                        AgentMessage.role,
                        AgentMessage.kind,
                        AgentMessage.assembly_revision,
                        AgentMessage.is_final,
                        AgentMessage.body_digest,
                        AgentMessage.body,
                        AgentMessage.created_at,
                    ],
                    source,
                )
                .returning(AgentMessage)
            )
            message = result.scalar_one()
            await session.commit()
            return message

    async def list_for_conversation(
        self,
        conversation_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentMessage]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.conversation_id == conversation_id)
                .order_by(AgentMessage.assembly_revision)
                .limit(limit)
                .offset(offset)
            )
            return list(rows)

    async def latest_revision(self, conversation_id: UUID) -> int | None:
        async with self._sessions() as session:
            revision = await session.scalar(
                select(func.max(AgentMessage.assembly_revision)).where(
                    AgentMessage.conversation_id == conversation_id
                )
            )
            return int(revision) if revision is not None else None

    async def find_user_message_by_digest(
        self, conversation_id: UUID, body_digest: str
    ) -> AgentMessage | None:
        """Return the newest persisted user message whose body hashes to
        ``body_digest`` (digest-verified payload recovery, review fix).

        The inbox item's ``payload_digest`` is ``sha256(text)`` for user
        messages and the message row's ``body_digest`` carries the same
        hash, so a digest match proves the re-submission text without any
        cross-table linkage.
        """
        async with self._sessions() as session:
            row = await session.scalar(
                select(AgentMessage)
                .where(
                    AgentMessage.conversation_id == conversation_id,
                    AgentMessage.role == "user",
                    AgentMessage.body_digest == body_digest,
                )
                .order_by(AgentMessage.assembly_revision.desc())
                .limit(1)
            )
            return row

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete message rows past their §16.1 retention ceiling.

        Non-final assembly checkpoints follow the 24-hour
        ``ASSEMBLY_CHECKPOINTS`` ceiling; final product messages follow the
        30-day ``FINAL_MESSAGES`` ceiling.  Both ceilings are wired from
        ``RETENTION_MATRIX`` via :data:`AGENT_ASSEMBLY_CHECKPOINT_RETENTION`
        and :data:`AGENT_FINAL_TIMELINE_RETENTION` (plan §15 startup purge
        sweep, §16.1 retention defaults).
        """
        observed_at = now or datetime.now(UTC)
        checkpoint_cutoff = observed_at - AGENT_ASSEMBLY_CHECKPOINT_RETENTION
        durable_cutoff = observed_at - AGENT_FINAL_TIMELINE_RETENTION
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentMessage).where(
                        or_(
                            and_(
                                AgentMessage.is_final.is_(False),
                                AgentMessage.created_at <= checkpoint_cutoff,
                            ),
                            and_(
                                AgentMessage.is_final.is_(True),
                                AgentMessage.created_at <= durable_cutoff,
                            ),
                        )
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count


class AgentEventRepository:
    """Canonical product events with a B-assigned monotonic conversation cursor
    (plan §4.4).

    ``database_seq`` is assigned by an atomic ``INSERT ... SELECT`` statement:
    the next sequence is computed inside the insert against the conversation's
    existing maximum, so it is database-assigned, monotonic per conversation,
    and safe under concurrent appends.

    Deduplication is part of the same single statement: the insert is guarded
    by ``WHERE NOT EXISTS`` on ``(conversation_id, dedup_key)``.  Because the
    statement reads and writes in one atomic step and SQLite serializes
    writers on the database write lock, concurrent appends of the same
    ``dedup_key`` for a conversation insert exactly one row and every caller
    receives the original event.  (There is no unique constraint on
    ``(conversation_id, dedup_key)`` in the schema; the atomic insert is the
    DB backstop.)
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def append(
        self,
        *,
        conversation_id: UUID,
        event_kind: str,
        dedup_key: str,
        payload_digest: str,
        run_id: UUID | None = None,
        ephemeral: bool = False,
        payload_json: str | None = None,
    ) -> AgentEvent:
        event, _inserted = await self.append_checked(
            conversation_id=conversation_id,
            event_kind=event_kind,
            dedup_key=dedup_key,
            payload_digest=payload_digest,
            run_id=run_id,
            ephemeral=ephemeral,
            payload_json=payload_json,
        )
        return event

    async def append_checked(
        self,
        *,
        conversation_id: UUID,
        event_kind: str,
        dedup_key: str,
        payload_digest: str,
        run_id: UUID | None = None,
        ephemeral: bool = False,
        payload_json: str | None = None,
    ) -> tuple[AgentEvent, bool]:
        """``append`` plus the dedup verdict (True when the row was inserted).

        Callers that fan out or assemble from the append (the live stream
        hub and the pipeline's message assembly) gate their work on the
        flag so a redelivered event is persisted-at-most-once but never
        re-published or re-assembled.
        """
        if payload_json is not None:
            payload_bytes = payload_json.encode("utf-8")
            if len(payload_bytes) > MAX_AGENT_EVENT_PAYLOAD_BYTES:
                raise ValueError(
                    f"event payload must not exceed {MAX_AGENT_EVENT_PAYLOAD_BYTES} bytes (64 KiB)"
                )
            # Digest invariant (M6a spec §4.2): storage and hash are the same
            # byte string, so the digest stays verifiable and payload/digest
            # drift fails fast instead of corrupting the projection silently.
            if hashlib.sha256(payload_bytes).hexdigest() != payload_digest:
                raise ValueError(
                    "payload_digest must equal sha256(payload_json) when a payload is provided"
                )
        observed_at = datetime.now(UTC)
        next_seq = (
            select(func.coalesce(func.max(AgentEvent.database_seq), 0) + 1)
            .where(AgentEvent.conversation_id == conversation_id)
            .scalar_subquery()
        )
        async with self._sessions() as session:
            result = await session.execute(
                insert(AgentEvent)
                .from_select(
                    [
                        AgentEvent.conversation_id,
                        AgentEvent.run_id,
                        AgentEvent.event_kind,
                        AgentEvent.dedup_key,
                        AgentEvent.database_seq,
                        AgentEvent.payload_digest,
                        AgentEvent.payload,
                        AgentEvent.ephemeral,
                        AgentEvent.created_at,
                    ],
                    select(
                        literal(conversation_id),
                        literal(run_id),
                        literal(event_kind),
                        literal(dedup_key),
                        next_seq,
                        literal(payload_digest),
                        literal(payload_json),
                        literal(ephemeral),
                        literal(observed_at),
                    ).where(
                        ~exists(
                            select(AgentEvent.id).where(
                                AgentEvent.conversation_id == conversation_id,
                                AgentEvent.dedup_key == dedup_key,
                            )
                        )
                    ),
                )
                .returning(AgentEvent)
            )
            event = result.scalar_one_or_none()
            if event is None:
                # Dedup hit: the same (conversation, dedup_key) was already
                # persisted, so return the original event.
                existing = await session.scalar(
                    select(AgentEvent).where(
                        AgentEvent.conversation_id == conversation_id,
                        AgentEvent.dedup_key == dedup_key,
                    )
                )
                # The atomic insert observed the row it skipped, so it must
                # still be visible in this transaction.
                assert existing is not None
                return existing, False
            await session.commit()
            return event, True

    async def list_since_cursor(
        self,
        conversation_id: UUID,
        cursor: int,
        *,
        limit: int | None = None,
    ) -> list[AgentEvent]:
        stmt = (
            select(AgentEvent)
            .where(
                AgentEvent.conversation_id == conversation_id,
                AgentEvent.database_seq > cursor,
            )
            .order_by(AgentEvent.database_seq)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        async with self._sessions() as session:
            rows = await session.scalars(stmt)
            return list(rows)

    async def list_for_conversation(
        self,
        conversation_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentEvent]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentEvent)
                .where(AgentEvent.conversation_id == conversation_id)
                .order_by(AgentEvent.database_seq)
                .limit(limit)
                .offset(offset)
            )
            return list(rows)

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete events past their §16.1 retention ceiling.

        Ephemeral events (high-frequency ``MESSAGE_DELTA`` streaming deltas)
        follow the 24-hour ``ASSEMBLY_CHECKPOINTS`` ceiling; canonical
        durable-timeline events follow the 30-day ``FINAL_MESSAGES`` ceiling.
        Both ceilings are wired from ``RETENTION_MATRIX`` via
        :data:`AGENT_ASSEMBLY_CHECKPOINT_RETENTION` and
        :data:`AGENT_FINAL_TIMELINE_RETENTION` (plan §15 startup purge sweep,
        §16.1 retention defaults), so the sweep bounds otherwise unbounded
        delta growth.
        """
        observed_at = now or datetime.now(UTC)
        ephemeral_cutoff = observed_at - AGENT_ASSEMBLY_CHECKPOINT_RETENTION
        durable_cutoff = observed_at - AGENT_FINAL_TIMELINE_RETENTION
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentEvent).where(
                        or_(
                            and_(
                                AgentEvent.ephemeral.is_(True),
                                AgentEvent.created_at <= ephemeral_cutoff,
                            ),
                            and_(
                                AgentEvent.ephemeral.is_(False),
                                AgentEvent.created_at <= durable_cutoff,
                            ),
                        )
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count
