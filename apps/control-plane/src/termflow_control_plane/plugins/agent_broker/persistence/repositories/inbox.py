"""Durable Agent inbox and side-effect tool-request repositories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, insert, literal, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.plugins.agent_broker.persistence.models import (
    AgentConversation,
    AgentInboxItem,
    AgentToolRequest,
)

from .common import AGENT_TERMINAL_RETENTION, AgentToolRequestKeyConflict


class AgentInboxRepository:
    """Durable typed Agent input queue (plan §4.2, §7).

    ``admission_seq`` is assigned by the database transaction, never by a
    client clock.  The assignment uses a single atomic ``INSERT ... SELECT``
    statement that computes ``COALESCE(MAX(admission_seq), 0) + 1`` for the
    conversation inside the insert itself.  Because the statement reads and
    writes in one atomic step and SQLite serializes writers on the database
    write lock, concurrent enqueues for the same conversation can never
    produce a duplicate or a gap in ``admission_seq``; the unique
    ``(conversation_id, admission_seq)`` constraint is the last line of
    defense.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def enqueue(
        self,
        *,
        conversation_id: UUID,
        kind: str,
        actor_id: str,
        actor_kind: str,
        idempotency_key: str,
        payload_digest: str,
        source: str,
        auth_epoch: int | None = None,
        causation_id: UUID | None = None,
        correlation_id: UUID | None = None,
        now: datetime | None = None,
    ) -> AgentInboxItem:
        observed_at = now or datetime.now(UTC)
        effective_correlation_id = correlation_id or uuid4()
        async with self._sessions() as session:
            item = await self._insert_pending(
                session,
                conversation_id=conversation_id,
                kind=kind,
                actor_id=actor_id,
                actor_kind=actor_kind,
                idempotency_key=idempotency_key,
                payload_digest=payload_digest,
                source=source,
                auth_epoch=auth_epoch,
                causation_id=causation_id,
                correlation_id=effective_correlation_id,
                now=observed_at,
            )
            await session.commit()
            return item

    @staticmethod
    async def _insert_pending(
        session: AsyncSession,
        *,
        conversation_id: UUID,
        kind: str,
        actor_id: str,
        actor_kind: str,
        idempotency_key: str,
        payload_digest: str,
        source: str,
        auth_epoch: int | None = None,
        causation_id: UUID | None = None,
        correlation_id: UUID | None = None,
        now: datetime | None = None,
    ) -> AgentInboxItem:
        """Insert one pending inbox item inside the caller's transaction.

        The DB-assigned ``admission_seq`` is computed atomically inside the
        ``INSERT ... SELECT`` statement (see :meth:`enqueue`); the helper
        never commits so callers can compose it with other writes (e.g. the
        draft consumption CAS) in one transaction.
        """
        observed_at = now or datetime.now(UTC)
        effective_correlation_id = correlation_id or uuid4()
        result = await session.execute(
            insert(AgentInboxItem)
            .from_select(
                [
                    AgentInboxItem.conversation_id,
                    AgentInboxItem.kind,
                    AgentInboxItem.actor_id,
                    AgentInboxItem.actor_kind,
                    AgentInboxItem.auth_epoch,
                    AgentInboxItem.admission_seq,
                    AgentInboxItem.idempotency_key,
                    AgentInboxItem.payload_digest,
                    AgentInboxItem.source,
                    AgentInboxItem.delivery_state,
                    AgentInboxItem.attempt_count,
                    AgentInboxItem.claim_owner,
                    AgentInboxItem.claim_expires_at,
                    AgentInboxItem.next_attempt_at,
                    AgentInboxItem.causation_id,
                    AgentInboxItem.correlation_id,
                    AgentInboxItem.created_at,
                ],
                select(
                    literal(conversation_id),
                    literal(kind),
                    literal(actor_id),
                    literal(actor_kind),
                    literal(auth_epoch),
                    func.coalesce(func.max(AgentInboxItem.admission_seq), 0) + 1,
                    literal(idempotency_key),
                    literal(payload_digest),
                    literal(source),
                    literal("pending"),
                    literal(0),
                    literal(None),
                    literal(None),
                    literal(observed_at),
                    literal(causation_id),
                    literal(effective_correlation_id),
                    literal(observed_at),
                ).where(AgentInboxItem.conversation_id == conversation_id),
            )
            .returning(AgentInboxItem)
        )
        return result.scalar_one()

    async def next_pending(
        self,
        *,
        conversation_id: UUID | None = None,
        limit: int = 10,
        now: datetime | None = None,
        after: tuple[UUID, int] | None = None,
    ) -> list[AgentInboxItem]:
        """Return claimable items using the composite claims index.

        An item is claimable when it is pending/retry-waiting/claimed, its
        retry deadline has passed, and either it has no claim lease or the
        lease has expired.  An expired ``claimed`` item is intentionally
        returned so a crashed worker's work can be reclaimed.

        ``after`` is a keyset cursor ``(conversation_id, admission_seq)``
        matching the result order: only rows strictly after the cursor are
        returned, so callers can page past a window fully blocked by a
        claim filter instead of starving later rows (review fix major-1).
        """
        observed_at = now or datetime.now(UTC)
        conditions = [
            AgentInboxItem.delivery_state.in_(("pending", "retry_wait", "claimed")),
            AgentInboxItem.next_attempt_at <= observed_at,
            or_(
                AgentInboxItem.claim_expires_at.is_(None),
                AgentInboxItem.claim_expires_at <= observed_at,
            ),
        ]
        if conversation_id is not None:
            conditions.append(AgentInboxItem.conversation_id == conversation_id)
        if after is not None:
            after_conversation_id, after_admission_seq = after
            conditions.append(
                or_(
                    AgentInboxItem.conversation_id > after_conversation_id,
                    and_(
                        AgentInboxItem.conversation_id == after_conversation_id,
                        AgentInboxItem.admission_seq > after_admission_seq,
                    ),
                )
            )
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentInboxItem)
                .where(*conditions)
                .order_by(
                    AgentInboxItem.conversation_id,
                    AgentInboxItem.admission_seq,
                )
                .limit(limit)
            )
            return list(rows)

    async def next_pending_for_binding(
        self,
        binding_id: UUID,
        *,
        limit: int = 10,
        now: datetime | None = None,
        after: tuple[int, UUID] | None = None,
    ) -> list[AgentInboxItem]:
        """Return claimable items for one binding's conversations (M4.5 §2).

        The shared inbox is not binding-scoped, so the claim candidates are
        filtered by joining the conversation's binding (M0 isolation).  This
        replaces the previous ``list_for_binding`` (default limit 50) scan:
        the 51st+ conversation's items were silently starved by that page.
        Claimability mirrors :meth:`next_pending`; the ordering puts the
        lowest admission sequence first so a batch can never re-order within
        a conversation.

        ``after`` is a keyset cursor ``(admission_seq, conversation_id)``
        matching the result order: only rows strictly after the cursor are
        returned, so callers can page past a window fully blocked by the
        claim filter instead of starving later rows (review fix major-1).
        """
        observed_at = now or datetime.now(UTC)
        conditions = [
            AgentConversation.binding_id == binding_id,
            AgentInboxItem.delivery_state.in_(("pending", "retry_wait", "claimed")),
            AgentInboxItem.next_attempt_at <= observed_at,
            or_(
                AgentInboxItem.claim_expires_at.is_(None),
                AgentInboxItem.claim_expires_at <= observed_at,
            ),
        ]
        if after is not None:
            after_admission_seq, after_conversation_id = after
            conditions.append(
                or_(
                    AgentInboxItem.admission_seq > after_admission_seq,
                    and_(
                        AgentInboxItem.admission_seq == after_admission_seq,
                        AgentInboxItem.conversation_id > after_conversation_id,
                    ),
                )
            )
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentInboxItem)
                .join(
                    AgentConversation,
                    AgentConversation.id == AgentInboxItem.conversation_id,
                )
                .where(*conditions)
                .order_by(
                    AgentInboxItem.admission_seq,
                    AgentInboxItem.conversation_id,
                )
                .limit(limit)
            )
            return list(rows)

    async def claim(
        self,
        item_id: UUID,
        owner: str,
        *,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> AgentInboxItem | None:
        """CAS-claim an item under an owner lease (fencing token).

        ``owner`` is the unique fencing token for this claim attempt; only
        that owner may later dispatch the item while the lease is live.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state.in_(("pending", "retry_wait", "claimed")),
                    AgentInboxItem.next_attempt_at <= observed_at,
                    or_(
                        AgentInboxItem.claim_expires_at.is_(None),
                        AgentInboxItem.claim_expires_at <= observed_at,
                    ),
                )
                .values(
                    delivery_state="claimed",
                    claim_owner=owner,
                    claim_expires_at=observed_at + timedelta(seconds=lease_seconds),
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def mark_dispatched(
        self,
        item_id: UUID,
        owner: str,
        *,
        now: datetime | None = None,
    ) -> AgentInboxItem | None:
        """Fence the dispatch on the live claim: only the lease holder can mark
        the item dispatched before the lease expires.

        The claim owner and lease are deliberately kept on the dispatched row:
        they double as the submission's persisted fencing identity and
        submission lease, so restart recovery can fence a started submission
        whose outcome is unproven (plan §7/§17).  The dispatched state is
        never re-claimed by the claim scan.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state == "claimed",
                    AgentInboxItem.claim_owner == owner,
                    AgentInboxItem.claim_expires_at > observed_at,
                )
                .values(
                    delivery_state="dispatched",
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def start_submission(
        self,
        item_id: UUID,
        owner: str,
        *,
        attempt_id: str,
        fencing_token: str,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> AgentInboxItem | None:
        """Commit ``submission_state=started`` before any network write (plan §7).

        The CAS succeeds only while the caller still holds the live claim.
        The started row persists the attempt/fencing identity as
        ``claim_owner = "<attempt_id>|<fencing_token>"`` and a fresh
        submission lease (``claim_expires_at``) so restart recovery can fence
        or surface the started submission without any in-memory state.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state == "claimed",
                    AgentInboxItem.claim_owner == owner,
                    AgentInboxItem.claim_expires_at > observed_at,
                )
                .values(
                    delivery_state="dispatched",
                    claim_owner=f"{attempt_id}|{fencing_token}",
                    claim_expires_at=observed_at + timedelta(seconds=lease_seconds),
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def mark_delivered(
        self,
        item_id: UUID,
    ) -> AgentInboxItem | None:
        """Prove the delivery accepted: ``dispatched`` -> ``delivered``.

        ``delivered`` is a persisted terminal state: the one-in-flight gate
        stops counting the item, freeing the conversation's next turn
        (plan §2.1 multi-turn conversations).
        """
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state == "dispatched",
                )
                .values(
                    delivery_state="delivered",
                    claim_owner=None,
                    claim_expires_at=None,
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def mark_delivery_unknown(
        self,
        item_id: UUID,
    ) -> AgentInboxItem | None:
        """Persist ``delivery_unknown``: uncertain delivery is a visible
        recoverable state, never an automatic duplicate action (plan §7/§17)."""
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state.in_(
                        ("claimed", "dispatched", "cancel_requested")
                    ),
                )
                .values(
                    delivery_state="delivery_unknown",
                    claim_owner=None,
                    claim_expires_at=None,
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def mark_cancel_requested(
        self,
        item_id: UUID,
    ) -> AgentInboxItem | None:
        """``dispatched`` -> ``cancel_requested`` before the backend cancel call.

        The submission lease is kept so recovery can fence a cancellation that
        died mid-flight; the terminal outcome is ``cancelled`` or
        ``delivery_unknown`` (plan §7: ``dispatched -> cancel_requested ->
        cancelled|unknown``).
        """
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state == "dispatched",
                )
                .values(delivery_state="cancel_requested")
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def list_started_with_expired_lease(
        self,
        *,
        now: datetime | None = None,
    ) -> list[AgentInboxItem]:
        """Started/cancel-requested submissions whose lease expired without a
        proven terminal outcome (restart recovery, plan §17).

        These rows are provably past their submission lease but their outcome
        is unproven, so recovery must fence them to ``delivered`` (reconciled)
        or ``delivery_unknown`` instead of re-offering them for delivery.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentInboxItem)
                .where(
                    AgentInboxItem.delivery_state.in_(("dispatched", "cancel_requested")),
                    AgentInboxItem.claim_expires_at.is_not(None),
                    AgentInboxItem.claim_expires_at <= observed_at,
                )
                .order_by(AgentInboxItem.admission_seq)
            )
            return list(rows)

    async def mark_retry(
        self,
        item_id: UUID,
        *,
        next_attempt_at: datetime,
    ) -> AgentInboxItem | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state.in_(("pending", "claimed", "retry_wait")),
                )
                .values(
                    delivery_state="retry_wait",
                    attempt_count=AgentInboxItem.attempt_count + 1,
                    next_attempt_at=next_attempt_at,
                    claim_owner=None,
                    claim_expires_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def dead_letter(
        self,
        item_id: UUID,
    ) -> AgentInboxItem | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state.in_(("pending", "claimed", "retry_wait")),
                )
                .values(
                    delivery_state="dead_letter",
                    claim_owner=None,
                    claim_expires_at=None,
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def mark_cancelled(
        self,
        item_id: UUID,
    ) -> AgentInboxItem | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentInboxItem)
                .where(
                    AgentInboxItem.id == item_id,
                    AgentInboxItem.delivery_state.in_(
                        ("pending", "claimed", "retry_wait", "cancel_requested")
                    ),
                )
                .values(
                    delivery_state="cancelled",
                    claim_owner=None,
                    claim_expires_at=None,
                    next_attempt_at=None,
                )
                .returning(AgentInboxItem)
            )
            item = result.scalar_one_or_none()
            await session.commit()
            return item

    async def get_by_idempotency_key(self, idempotency_key: str) -> AgentInboxItem | None:
        async with self._sessions() as session:
            item: AgentInboxItem | None = await session.scalar(
                select(AgentInboxItem).where(AgentInboxItem.idempotency_key == idempotency_key)
            )
            return item

    async def list_for_conversation(
        self,
        conversation_id: UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentInboxItem]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentInboxItem)
                .where(AgentInboxItem.conversation_id == conversation_id)
                .order_by(AgentInboxItem.admission_seq)
                .limit(limit)
                .offset(offset)
            )
            return list(rows)

    async def purge_terminal(
        self,
        *,
        now: datetime | None = None,
        older_than: timedelta = AGENT_TERMINAL_RETENTION,
    ) -> int:
        """Delete terminal-state rows after the retention window (plan §15).

        ``delivered``, ``delivery_unknown``, ``dead_letter``, and ``cancelled``
        deliveries are terminal recovery states; their admission rows are
        retained for the configured window and then removed by the startup
        purge sweep.
        """
        observed_at = now or datetime.now(UTC)
        cutoff = observed_at - older_than
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentInboxItem).where(
                        AgentInboxItem.delivery_state.in_(
                            (
                                "dead_letter",
                                "cancelled",
                                "delivered",
                                "delivery_unknown",
                            )
                        ),
                        AgentInboxItem.created_at <= cutoff,
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count


class AgentToolRequestRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        tool_call_id: str,
        request_key: str,
        arguments_digest: str,
        run_id: UUID | None = None,
    ) -> AgentToolRequest:
        async with self._sessions() as session:
            request = AgentToolRequest(
                binding_id=binding_id,
                run_id=run_id,
                tool_call_id=tool_call_id,
                request_key=request_key,
                arguments_digest=arguments_digest,
            )
            session.add(request)
            await session.commit()
            return request

    async def get_by_key(self, request_key: str) -> AgentToolRequest | None:
        async with self._sessions() as session:
            request: AgentToolRequest | None = await session.scalar(
                select(AgentToolRequest).where(AgentToolRequest.request_key == request_key)
            )
            return request

    async def record_result(self, request_key: str, result_digest: str) -> AgentToolRequest | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentToolRequest)
                .where(AgentToolRequest.request_key == request_key)
                .values(recorded_result_digest=result_digest)
                .returning(AgentToolRequest)
            )
            request = result.scalar_one_or_none()
            await session.commit()
            return request

    async def reject_duplicate_key_different_args(
        self, request_key: str, arguments_digest: str
    ) -> AgentToolRequest | None:
        """Guard a side-effect replay: the request key is single-use for its
        canonical arguments hash.  Same key + same digest returns the recorded
        row; same key + a different digest is rejected."""
        async with self._sessions() as session:
            request: AgentToolRequest | None = await session.scalar(
                select(AgentToolRequest).where(AgentToolRequest.request_key == request_key)
            )
            if request is None:
                return None
            if request.arguments_digest != arguments_digest:
                raise AgentToolRequestKeyConflict(request_key)
            return request
