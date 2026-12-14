"""Agent token, pane policy, approval request, and approval audit repositories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.repositories.common import _encode_scopes
from termflow_control_plane.plugins.agent_broker.persistence.models import (
    AgentToken,
    ApprovalAuditEvent,
    ApprovalRequest,
    PanePolicy,
)

from .common import AGENT_APPROVAL_AUDIT_RETENTION


class AgentTokenRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        token_hash: str,
        scopes: tuple[str, ...],
        expiry_epoch: int,
        binding_epoch: int,
    ) -> AgentToken:
        async with self._sessions() as session:
            token = AgentToken(
                binding_id=binding_id,
                token_hash=token_hash,
                scopes=_encode_scopes(scopes),
                expiry_epoch=expiry_epoch,
                binding_epoch=binding_epoch,
            )
            session.add(token)
            await session.commit()
            return token

    async def get_by_hash(self, token_hash: str) -> AgentToken | None:
        """Look up a token that is neither revoked nor expired.

        Fail closed: a revoked token must never authenticate again, so the
        lookup excludes rows that carry a ``revoked_at`` stamp.
        """
        async with self._sessions() as session:
            token: AgentToken | None = await session.scalar(
                select(AgentToken).where(
                    AgentToken.token_hash == token_hash,
                    AgentToken.revoked_at.is_(None),
                )
            )
            return token

    async def list_for_binding(self, binding_id: UUID) -> list[AgentToken]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentToken)
                .where(AgentToken.binding_id == binding_id)
                .order_by(AgentToken.created_at)
            )
            return list(rows)

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete tokens whose expiry epoch has passed (plan §15 purge sweep)."""
        observed_at = now or datetime.now(UTC)
        cutoff_epoch = int(observed_at.timestamp())
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentToken).where(AgentToken.expiry_epoch <= cutoff_epoch)
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count

    async def revoke(
        self,
        token_hash: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentToken)
                .where(
                    AgentToken.token_hash == token_hash,
                    AgentToken.revoked_at.is_(None),
                )
                .values(revoked_at=observed_at)
                .returning(AgentToken.id)
            )
            revoked = result.scalar_one_or_none() is not None
            await session.commit()
            return revoked

    async def expire_all_for_binding(
        self,
        binding_id: UUID,
        *,
        now: datetime | None = None,
    ) -> int:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    update(AgentToken)
                    .where(
                        AgentToken.binding_id == binding_id,
                        AgentToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=observed_at)
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count


class PanePolicyRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def set_policy(
        self,
        *,
        binding_id: UUID,
        pane_id: str,
        allowed: bool,
    ) -> PanePolicy:
        async with self._sessions() as session:
            policy = await session.scalar(
                select(PanePolicy).where(
                    PanePolicy.binding_id == binding_id,
                    PanePolicy.pane_id == pane_id,
                )
            )
            if policy is None:
                policy = PanePolicy(
                    binding_id=binding_id,
                    pane_id=pane_id,
                    allowed=allowed,
                )
                session.add(policy)
            else:
                policy.allowed = allowed
            await session.commit()
            return policy

    async def get_for_binding(self, binding_id: UUID) -> list[PanePolicy]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(PanePolicy)
                .where(PanePolicy.binding_id == binding_id)
                .order_by(PanePolicy.pane_id)
            )
            return list(rows)

    async def pane_allowed(self, binding_id: UUID, pane_id: str) -> bool | None:
        async with self._sessions() as session:
            allowed = await session.scalar(
                select(PanePolicy.allowed).where(
                    PanePolicy.binding_id == binding_id,
                    PanePolicy.pane_id == pane_id,
                )
            )
            return allowed


class ApprovalRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        conversation_id: UUID,
        tool_call_id: str,
        canonical_hash: str,
        auth_epoch: int,
        expires_at: datetime,
        run_id: UUID | None = None,
        state: str = "pending",
        pane_id: str | None = None,
        operation: str | None = None,
        intent_summary: str | None = None,
    ) -> ApprovalRequest:
        async with self._sessions() as session:
            approval = ApprovalRequest(
                binding_id=binding_id,
                conversation_id=conversation_id,
                run_id=run_id,
                tool_call_id=tool_call_id,
                canonical_hash=canonical_hash,
                state=state,
                expires_at=expires_at,
                auth_epoch=auth_epoch,
                pane_id=pane_id,
                operation=operation,
                intent_summary=intent_summary,
            )
            session.add(approval)
            await session.commit()
            return approval

    async def get_by_id(self, approval_id: UUID) -> ApprovalRequest | None:
        async with self._sessions() as session:
            return await session.get(ApprovalRequest, approval_id)

    async def get_by_tool_call(
        self, conversation_id: UUID, tool_call_id: str
    ) -> ApprovalRequest | None:
        async with self._sessions() as session:
            approval: ApprovalRequest | None = await session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.conversation_id == conversation_id,
                    ApprovalRequest.tool_call_id == tool_call_id,
                )
            )
            return approval

    async def find_pending_for_conversation(self, conversation_id: UUID) -> ApprovalRequest | None:
        """Return the oldest pending approval of one conversation, if any."""
        async with self._sessions() as session:
            approval: ApprovalRequest | None = await session.scalar(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.conversation_id == conversation_id,
                    ApprovalRequest.state == "pending",
                )
                .order_by(ApprovalRequest.created_at)
                .limit(1)
            )
            return approval

    async def set_state(
        self,
        approval_id: UUID,
        new_state: str,
        *,
        expected_state: str = "pending",
        decision: str | None = None,
        now: datetime | None = None,
    ) -> ApprovalRequest | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            if new_state == expected_state:
                # A no-op transition must not stamp decided_at on a decision.
                return await session.get(ApprovalRequest, approval_id)
            result = await session.execute(
                update(ApprovalRequest)
                .where(
                    ApprovalRequest.id == approval_id,
                    ApprovalRequest.state == expected_state,
                )
                .values(
                    state=new_state,
                    decided_at=observed_at,
                    decision=decision,
                )
                .returning(ApprovalRequest)
            )
            approval = result.scalar_one_or_none()
            await session.commit()
            return approval

    async def expire_pending(self, *, now: datetime | None = None) -> list[ApprovalRequest]:
        """Sweep pending AND approved requests whose expiry passed (M5.2).

        Returns the swept rows so the policy can record one ``expired``
        audit event per row; ``approved`` rows past expiry are the
        "decided but never executed" zombies the synchronous tool flow can
        never leave behind, and the sweep finishes them the same way.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(ApprovalRequest)
                .where(
                    ApprovalRequest.state.in_(("pending", "approved")),
                    ApprovalRequest.expires_at <= observed_at,
                )
                .values(state="expired", decided_at=observed_at, decision="expired")
                .returning(ApprovalRequest)
            )
            rows = list(result.scalars())
            await session.commit()
            return rows


class ApprovalAuditRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        event_type: str,
        approval_id: UUID,
        binding_id: UUID,
        instance_id: UUID | None,
        runtime_epoch: int | None,
        conversation_id: UUID,
        run_id: UUID | None,
        tool_call_id: str,
        pane_id: str | None,
        operation: str | None,
        input_bytes: int | None,
        canonical_hash: str,
        auth_epoch: int,
        actor: str | None,
        outcome: str | None,
        error_code: str | None,
    ) -> ApprovalAuditEvent:
        async with self._sessions() as session:
            event = ApprovalAuditEvent(
                event_type=event_type,
                approval_id=approval_id,
                binding_id=binding_id,
                instance_id=instance_id,
                runtime_epoch=runtime_epoch,
                conversation_id=conversation_id,
                run_id=run_id,
                tool_call_id=tool_call_id,
                pane_id=pane_id,
                operation=operation,
                input_bytes=input_bytes,
                canonical_hash=canonical_hash,
                auth_epoch=auth_epoch,
                actor=actor,
                outcome=outcome,
                error_code=error_code,
            )
            session.add(event)
            await session.commit()
            return event

    async def list_for_approval(self, approval_id: UUID) -> list[ApprovalAuditEvent]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ApprovalAuditEvent)
                .where(ApprovalAuditEvent.approval_id == approval_id)
                .order_by(ApprovalAuditEvent.created_at)
            )
            return list(rows)

    async def purge_expired(
        self, *, now: datetime | None = None, older_than: timedelta = AGENT_APPROVAL_AUDIT_RETENTION
    ) -> int:
        """Delete metadata rows after the 90-day retention window (spec §7)."""
        observed_at = now or datetime.now(UTC)
        cutoff = observed_at - older_than
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(ApprovalAuditEvent).where(ApprovalAuditEvent.created_at <= cutoff)
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count
