"""Durable cleanup tombstone, receipt, and metadata-only diagnostics repositories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.repositories.common import digest_secret
from termflow_control_plane.plugins.agent_broker.persistence.models import (
    AgentCleanupJob,
    AgentCleanupReceipt,
    AgentDiagnostic,
)

from .common import AGENT_TERMINAL_RETENTION

#: Receipts whose durable deletion B proves by itself (its own rows, runtime
#: attestations and backend sessions).  The target-level cleanup handlers
#: confirm exactly these; everything else needs external evidence.
_INTERNAL_CLEANUP_RECEIPT_KINDS = frozenset(
    {
        "conversation",
        "binding",
        "profile",
        "term",
        "installation",
        "b_row",
        "watch",
        "approval",
        "agent_token",
        "pane_policy",
        "agent_event",
        "agent_message",
        "agent_inbox",
        "agent_run",
        "agent_tool_request",
        "backend_session",
    }
)

#: Receipts only the deployment can confirm through the cleanup-helper API
#: (provider retention, database backup, runtime/container artifacts).  A job
#: whose only pending receipts are these is waiting on deployment evidence,
#: not on B work, so retries must not touch, borrow or clobber their state.
_HELPER_CLEANUP_RECEIPT_KINDS = frozenset(
    {
        "container",
        "volume",
        "log",
        "provider",
        "runtime",
        "runtime_attestation",
        "runtime_volume",
        "container_log",
        "provider_retention",
        "sqlite_wal_backup",
    }
)


class CleanupJobRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @staticmethod
    def _receipt_values(
        *,
        artifact_kind: str,
        artifact_ref: str,
        state: str = "pending",
        policy_reason: str | None = None,
        policy_version: str | None = None,
        evidence_digest: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        observed = now or datetime.now(UTC)
        return {
            "artifact_kind": artifact_kind,
            "artifact_ref": artifact_ref,
            "state": state,
            "attempt_count": 0,
            "last_error": None,
            "next_attempt_at": None,
            "evidence_digest": evidence_digest,
            "policy_reason": policy_reason,
            "policy_version": policy_version,
            "confirmed_at": observed if state in {"confirmed", "not_applicable"} else None,
            "created_at": observed,
            "updated_at": observed,
        }

    async def _claim_job(
        self,
        session: AsyncSession,
        *,
        target_kind: str,
        target_ref: str,
        term_id: UUID | None,
        installation_id: UUID | None,
        state: str,
        manifest_version: int,
        next_attempt_at: datetime | None,
    ) -> tuple[AgentCleanupJob, bool]:
        observed = datetime.now(UTC)
        values: dict[str, object] = {
            "term_id": term_id,
            "installation_id": installation_id,
            "target_kind": target_kind,
            "target_ref": target_ref,
            "state": state,
            "manifest_version": manifest_version,
            "attempt_count": 0,
            "last_error": None,
            "next_attempt_at": next_attempt_at,
            "completed_at": observed if state == "completed" else None,
            "created_at": observed,
            "updated_at": observed,
        }
        bind = session.get_bind()
        dialect = bind.dialect.name
        inserted_id: UUID | None = None
        statement: Any
        if dialect == "sqlite":
            statement = sqlite_insert(AgentCleanupJob).values(**values)
            statement = statement.on_conflict_do_nothing(
                index_elements=[AgentCleanupJob.target_kind, AgentCleanupJob.target_ref]
            ).returning(AgentCleanupJob.id)
            inserted_id = cast(UUID | None, (await session.execute(statement)).scalar_one_or_none())
        elif dialect == "postgresql":
            statement = postgresql_insert(AgentCleanupJob).values(**values)
            statement = statement.on_conflict_do_nothing(
                index_elements=[AgentCleanupJob.target_kind, AgentCleanupJob.target_ref]
            ).returning(AgentCleanupJob.id)
            inserted_id = cast(UUID | None, (await session.execute(statement)).scalar_one_or_none())
        else:
            try:
                candidate = AgentCleanupJob(**values)
                session.add(candidate)
                await session.flush()
                inserted_id = candidate.id
            except IntegrityError:
                await session.rollback()

        if inserted_id is not None:
            job = await session.get(AgentCleanupJob, inserted_id)
            if job is None:
                raise RuntimeError("cleanup manifest insert returned no row")
            return job, True
        job = await session.scalar(
            select(AgentCleanupJob).where(
                AgentCleanupJob.target_kind == target_kind,
                AgentCleanupJob.target_ref == target_ref,
            )
        )
        if job is None:
            raise RuntimeError("cleanup manifest claim lost without an existing row")
        return job, False

    async def create_manifest(
        self,
        *,
        target_kind: str,
        target_ref: str,
        receipts: list[dict[str, object]],
        term_id: UUID | None = None,
        installation_id: UUID | None = None,
        manifest_version: int = 1,
        state: str = "pending",
        next_attempt_at: datetime | None = None,
    ) -> tuple[AgentCleanupJob, bool]:
        """Atomically create or reuse a target's cleanup manifest."""

        async with self._sessions() as session:
            job, owner = await self._claim_job(
                session,
                target_kind=target_kind,
                target_ref=target_ref,
                term_id=term_id,
                installation_id=installation_id,
                state=state,
                manifest_version=manifest_version,
                next_attempt_at=next_attempt_at,
            )
            if owner:
                for values in receipts:
                    session.add(AgentCleanupReceipt(cleanup_job_id=job.id, **values))
                await session.flush()
            await session.commit()
            return job, owner

    async def create(
        self,
        *,
        target_kind: str,
        target_ref: str,
        term_id: UUID | None = None,
        installation_id: UUID | None = None,
        state: str = "pending",
        next_attempt_at: datetime | None = None,
    ) -> AgentCleanupJob:
        # Keep the legacy call shape while ensuring every new job has at
        # least one auditable manifest entry.
        receipt = self._receipt_values(
            artifact_kind=target_kind,
            artifact_ref=target_ref,
            state="confirmed" if state == "completed" else "pending",
            evidence_digest=(
                digest_secret(f"legacy:{target_kind}:{target_ref}")
                if state == "completed"
                else None
            ),
        )
        job, _ = await self.create_manifest(
            target_kind=target_kind,
            target_ref=target_ref,
            receipts=[receipt],
            term_id=term_id,
            installation_id=installation_id,
            state=state,
            next_attempt_at=next_attempt_at,
        )
        return job

    async def get(self, job_id: UUID) -> AgentCleanupJob | None:
        async with self._sessions() as session:
            return await session.get(AgentCleanupJob, job_id)

    async def get_by_target(
        self,
        *,
        target_kind: str,
        target_ref: str,
    ) -> AgentCleanupJob | None:
        async with self._sessions() as session:
            return cast(
                AgentCleanupJob | None,
                await session.scalar(
                    select(AgentCleanupJob).where(
                        AgentCleanupJob.target_kind == target_kind,
                        AgentCleanupJob.target_ref == target_ref,
                    )
                ),
            )

    async def list_receipts(self, job_id: UUID) -> list[AgentCleanupReceipt]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentCleanupReceipt)
                .where(AgentCleanupReceipt.cleanup_job_id == job_id)
                .order_by(AgentCleanupReceipt.created_at, AgentCleanupReceipt.id)
            )
            return list(rows)

    async def has_actionable_receipts(self, job_id: UUID) -> bool:
        """Whether the job still has pending work only B can complete.

        ``False`` means every pending receipt needs the cleanup-helper API
        (provider retention, database backup, runtime/container artifacts), so
        the target-level retry handlers have nothing to do and must leave the
        job's recorded external state untouched.
        """
        async with self._sessions() as session:
            found = await session.scalar(
                select(AgentCleanupReceipt.id)
                .where(
                    AgentCleanupReceipt.cleanup_job_id == job_id,
                    AgentCleanupReceipt.state == "pending",
                    AgentCleanupReceipt.artifact_kind.in_(_INTERNAL_CLEANUP_RECEIPT_KINDS),
                )
                .limit(1)
            )
            return found is not None

    async def _refresh_job_state(
        self,
        session: AsyncSession,
        job_id: UUID,
        *,
        now: datetime,
    ) -> AgentCleanupJob | None:
        job = await session.get(AgentCleanupJob, job_id)
        if job is None:
            return None
        receipts = list(
            await session.scalars(
                select(AgentCleanupReceipt).where(AgentCleanupReceipt.cleanup_job_id == job_id)
            )
        )
        if not receipts:
            # Empty manifests are never successful.  This also repairs a
            # pre-0012 row that was incorrectly marked completed.
            if job.state == "completed":
                job.state = "pending"
                job.completed_at = None
            return job
        if any(receipt.state == "dead_letter" for receipt in receipts):
            job.state = "dead_letter"
            job.completed_at = None
        elif all(
            receipt.state == "confirmed"
            or (
                receipt.state == "not_applicable"
                and receipt.policy_reason
                and receipt.policy_reason.strip()
                and receipt.policy_version
                and receipt.policy_version.strip()
            )
            for receipt in receipts
        ):
            job.state = "completed"
            job.completed_at = job.completed_at or now
        else:
            job.state = "pending"
            job.completed_at = None
        job.updated_at = now
        return job

    async def refresh_state(
        self,
        job_id: UUID,
        *,
        now: datetime | None = None,
    ) -> AgentCleanupJob | None:
        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            job = await self._refresh_job_state(session, job_id, now=observed)
            await session.commit()
            return job

    async def mark_receipt_attempt(
        self,
        receipt_id: UUID,
        *,
        next_attempt_at: datetime,
        last_error: str | None = None,
        now: datetime | None = None,
    ) -> AgentCleanupReceipt | None:
        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentCleanupReceipt)
                .where(
                    AgentCleanupReceipt.id == receipt_id,
                    AgentCleanupReceipt.state == "pending",
                )
                .values(
                    attempt_count=AgentCleanupReceipt.attempt_count + 1,
                    next_attempt_at=next_attempt_at,
                    last_error=last_error,
                    updated_at=observed,
                )
                .returning(AgentCleanupReceipt)
            )
            receipt = result.scalar_one_or_none()
            if receipt is not None:
                await self._refresh_job_state(session, receipt.cleanup_job_id, now=observed)
            await session.commit()
            return receipt

    async def mark_receipt_confirmed(
        self,
        receipt_id: UUID,
        *,
        evidence_digest: str,
        now: datetime | None = None,
    ) -> AgentCleanupReceipt | None:
        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            receipt = await session.get(AgentCleanupReceipt, receipt_id)
            if receipt is None:
                return None
            if receipt.state == "confirmed":
                if receipt.evidence_digest != evidence_digest:
                    raise ValueError("receipt evidence conflicts with prior confirmation")
                return receipt
            if receipt.state != "pending":
                raise ValueError("receipt is not confirmable")
            receipt.state = "confirmed"
            receipt.evidence_digest = evidence_digest
            receipt.confirmed_at = observed
            receipt.next_attempt_at = None
            receipt.last_error = None
            receipt.updated_at = observed
            await self._refresh_job_state(session, receipt.cleanup_job_id, now=observed)
            await session.commit()
            return receipt

    async def mark_receipt_not_applicable(
        self,
        receipt_id: UUID,
        *,
        policy_reason: str,
        policy_version: str,
        now: datetime | None = None,
    ) -> AgentCleanupReceipt | None:
        if not policy_reason.strip() or not policy_version.strip():
            raise ValueError("not_applicable receipts require policy reason and version")
        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            receipt = await session.get(AgentCleanupReceipt, receipt_id)
            if receipt is None:
                return None
            if receipt.state == "not_applicable":
                if (
                    receipt.policy_reason != policy_reason
                    or receipt.policy_version != policy_version
                ):
                    raise ValueError("receipt policy conflicts with prior decision")
                return receipt
            if receipt.state != "pending":
                raise ValueError("receipt is not transitionable")
            receipt.state = "not_applicable"
            receipt.policy_reason = policy_reason
            receipt.policy_version = policy_version
            receipt.confirmed_at = observed
            receipt.next_attempt_at = None
            receipt.last_error = None
            receipt.updated_at = observed
            await self._refresh_job_state(session, receipt.cleanup_job_id, now=observed)
            await session.commit()
            return receipt

    async def mark_receipt_dead_letter(
        self,
        receipt_id: UUID,
        *,
        reason: str,
        now: datetime | None = None,
    ) -> AgentCleanupReceipt | None:
        if not reason.strip():
            raise ValueError("dead-letter reason must not be empty")
        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            receipt = await session.get(AgentCleanupReceipt, receipt_id)
            if receipt is None:
                return None
            if receipt.state == "dead_letter":
                return receipt
            if receipt.state in {"confirmed", "not_applicable"}:
                raise ValueError("terminal receipt cannot become dead-letter")
            receipt.state = "dead_letter"
            receipt.last_error = reason[:1024]
            receipt.policy_reason = reason[:128]
            receipt.next_attempt_at = None
            receipt.updated_at = observed
            await self._refresh_job_state(session, receipt.cleanup_job_id, now=observed)
            await session.commit()
            return receipt

    async def confirm_pending_internal(
        self,
        job_id: UUID,
        *,
        evidence_digest: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Confirm all pending receipts after a B-owned cleanup handler."""

        observed = now or datetime.now(UTC)
        async with self._sessions() as session:
            receipts = list(
                await session.scalars(
                    select(AgentCleanupReceipt).where(
                        AgentCleanupReceipt.cleanup_job_id == job_id,
                        AgentCleanupReceipt.state == "pending",
                        AgentCleanupReceipt.artifact_kind.in_(_INTERNAL_CLEANUP_RECEIPT_KINDS),
                    )
                )
            )
            for receipt in receipts:
                receipt.state = "confirmed"
                receipt.evidence_digest = evidence_digest or digest_secret(
                    f"cleanup:{job_id}:{receipt.artifact_kind}:{receipt.artifact_ref}"
                )
                receipt.confirmed_at = observed
                receipt.next_attempt_at = None
                receipt.last_error = None
                receipt.updated_at = observed
            await self._refresh_job_state(session, job_id, now=observed)
            await session.commit()
            return len(receipts)

    async def confirm_helper(
        self,
        *,
        job_id: UUID,
        receipt_id: UUID,
        artifact_ref: str,
        result: str,
        evidence_digest: str | None,
        reason_code: str | None,
        idempotency_key: UUID,
    ) -> AgentCleanupReceipt:
        observed = datetime.now(UTC)
        async with self._sessions() as session:
            changed: AgentCleanupReceipt | None = await session.scalar(
                update(AgentCleanupReceipt)
                .where(
                    AgentCleanupReceipt.id == receipt_id,
                    AgentCleanupReceipt.cleanup_job_id == job_id,
                    AgentCleanupReceipt.artifact_ref == artifact_ref,
                    AgentCleanupReceipt.artifact_kind.in_(_HELPER_CLEANUP_RECEIPT_KINDS),
                    AgentCleanupReceipt.state == "pending",
                    AgentCleanupReceipt.confirmation_key.is_(None),
                )
                .values(
                    state=result,
                    evidence_digest=evidence_digest,
                    policy_reason=reason_code,
                    confirmation_key=idempotency_key,
                    confirmed_at=observed if result == "confirmed" else None,
                    last_error=reason_code,
                    next_attempt_at=None,
                    updated_at=observed,
                )
                .returning(AgentCleanupReceipt)
            )
            if changed is None:
                existing = await session.get(AgentCleanupReceipt, receipt_id)
                if existing is None or existing.cleanup_job_id != job_id:
                    raise KeyError(receipt_id)
                if (
                    existing.artifact_ref != artifact_ref
                    or existing.state != result
                    or existing.confirmation_key != idempotency_key
                    or existing.evidence_digest != evidence_digest
                    or existing.policy_reason != reason_code
                ):
                    raise ValueError("cleanup confirmation conflict")
                return existing
            await self._refresh_job_state(session, job_id, now=observed)
            await session.commit()
            return changed

    async def list_pending(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> list[AgentCleanupJob]:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentCleanupJob)
                .where(
                    AgentCleanupJob.state == "pending",
                    or_(
                        AgentCleanupJob.next_attempt_at.is_(None),
                        AgentCleanupJob.next_attempt_at <= observed_at,
                    ),
                )
                .order_by(AgentCleanupJob.created_at)
                .limit(limit)
            )
            return list(rows)

    async def list_pending_retry_now(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> list[AgentCleanupJob]:
        """Pending jobs due now, plus any pending job whose previous attempt
        failed because no cleanup handler was registered.

        The handlers are registered by the plugin startup; a job that the
        pre-startup recovery swept before registration recorded that error
        and a retry backoff.  Once the handlers exist the backoff no longer
        needs to be honored, so the plugin's first cleanup sweep includes
        those rows even when they are not due yet.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentCleanupJob)
                .where(
                    AgentCleanupJob.state == "pending",
                    or_(
                        AgentCleanupJob.next_attempt_at.is_(None),
                        AgentCleanupJob.next_attempt_at <= observed_at,
                        AgentCleanupJob.last_error.like("no cleanup handler registered%"),
                    ),
                )
                .order_by(AgentCleanupJob.created_at)
                .limit(limit)
            )
            return list(rows)

    async def record_attempt(
        self,
        job_id: UUID,
        *,
        next_attempt_at: datetime,
        last_error: str | None = None,
    ) -> AgentCleanupJob | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentCleanupJob)
                .where(AgentCleanupJob.id == job_id)
                .values(
                    attempt_count=AgentCleanupJob.attempt_count + 1,
                    next_attempt_at=next_attempt_at,
                    last_error=last_error,
                    updated_at=observed_at,
                )
                .returning(AgentCleanupJob)
            )
            job = result.scalar_one_or_none()
            if job is not None:
                await session.execute(
                    update(AgentCleanupReceipt)
                    .where(
                        AgentCleanupReceipt.cleanup_job_id == job_id,
                        AgentCleanupReceipt.state == "pending",
                        # Helper-confirmed receipts keep their own evidence
                        # state: a target-level retry failure must never
                        # overwrite "awaiting deployment confirmation" with a
                        # B-side error.
                        AgentCleanupReceipt.artifact_kind.in_(_INTERNAL_CLEANUP_RECEIPT_KINDS),
                    )
                    .values(
                        attempt_count=AgentCleanupReceipt.attempt_count + 1,
                        next_attempt_at=next_attempt_at,
                        last_error=last_error,
                        updated_at=observed_at,
                    )
                )
            await session.commit()
            return job

    async def complete(
        self,
        job_id: UUID,
        *,
        now: datetime | None = None,
    ) -> AgentCleanupJob | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            job = await self._refresh_job_state(session, job_id, now=observed_at)
            if job is None or job.state != "completed":
                await session.rollback()
                return None
            await session.commit()
            return job

    async def dead_letter(
        self,
        job_id: UUID,
        *,
        last_error: str | None = None,
        now: datetime | None = None,
    ) -> AgentCleanupJob | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentCleanupJob)
                .where(
                    AgentCleanupJob.id == job_id,
                    AgentCleanupJob.state == "pending",
                )
                .values(
                    state="dead_letter",
                    last_error=last_error,
                    completed_at=None,
                    updated_at=observed_at,
                )
                .returning(AgentCleanupJob)
            )
            job = result.scalar_one_or_none()
            await session.commit()
            return job

    async def purge_completed(
        self,
        *,
        now: datetime | None = None,
        older_than: timedelta = AGENT_TERMINAL_RETENTION,
    ) -> int:
        """Delete confirmed tombstones after the retention window (plan §15,
        §16.1: confirmed cleanup tombstones are retained 30 days).

        Only resolved jobs (``completed`` or ``dead_letter``) are removed;
        pending tombstones stay pending until cleanup is confirmed.
        """
        observed_at = now or datetime.now(UTC)
        cutoff = observed_at - older_than
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentCleanupJob).where(
                        AgentCleanupJob.state.in_(("completed", "dead_letter")),
                        AgentCleanupJob.updated_at <= cutoff,
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count


class DiagnosticsRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def append(
        self,
        *,
        conversation_id: UUID | None,
        event_kind: str,
        correlation_hash: str,
        ttl_expires_at: datetime,
        provider_type: str | None = None,
        provider_session_id: str | None = None,
        provider_run_id: str | None = None,
        error_code: str | None = None,
        payload_metadata: str | None = None,
    ) -> AgentDiagnostic:
        async with self._sessions() as session:
            diagnostic = AgentDiagnostic(
                conversation_id=conversation_id,
                event_kind=event_kind,
                provider_type=provider_type,
                provider_session_id=provider_session_id,
                provider_run_id=provider_run_id,
                error_code=error_code,
                correlation_hash=correlation_hash,
                payload_metadata=payload_metadata,
                ttl_expires_at=ttl_expires_at,
            )
            session.add(diagnostic)
            await session.commit()
            return diagnostic

    async def prune_expired(self, *, now: datetime | None = None) -> int:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(AgentDiagnostic).where(AgentDiagnostic.ttl_expires_at <= observed_at)
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count
