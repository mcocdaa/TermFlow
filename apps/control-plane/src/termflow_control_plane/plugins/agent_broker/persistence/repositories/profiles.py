"""Agent profile, binding, setup receipt, memory scope, and disclosure repositories."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.plugins.agent_broker.persistence.models import (
    AgentBinding,
    AgentMemoryScope,
    AgentProfile,
    AgentProviderDisclosureAcceptance,
    AgentSetupReceipt,
)

from .common import _ACTIVE_BINDING_STATES, AgentProfileNameConflict


class AgentSetupReceiptRepository:
    """Durable setup idempotency receipts.

    ``claim_in_session`` is deliberately composable with the provisioning
    transaction.  The unique database key, rather than process-local state,
    arbitrates concurrent requests from independent workers.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get_by_idempotency_key(self, idempotency_key: UUID) -> AgentSetupReceipt | None:
        async with self._sessions() as session:
            return cast(
                AgentSetupReceipt | None,
                await session.scalar(
                    select(AgentSetupReceipt).where(
                        AgentSetupReceipt.idempotency_key == idempotency_key
                    )
                ),
            )

    async def get_latest_for_term(self, term_id: UUID) -> AgentSetupReceipt | None:
        async with self._sessions() as session:
            return cast(
                AgentSetupReceipt | None,
                await session.scalar(
                    select(AgentSetupReceipt)
                    .where(AgentSetupReceipt.term_id == term_id)
                    .order_by(AgentSetupReceipt.created_at.desc())
                    .limit(1)
                ),
            )

    @staticmethod
    async def claim_in_session(
        session: AsyncSession,
        *,
        idempotency_key: UUID,
        request_digest: str,
        term_id: UUID,
    ) -> tuple[AgentSetupReceipt, bool]:
        """Claim a key, returning ``(receipt, is_owner)``.

        SQLite and PostgreSQL use their native ``ON CONFLICT DO NOTHING``
        forms.  The insert is the first write in the caller's transaction;
        therefore a losing concurrent request can safely roll back and read
        the committed winner without touching the aggregate.
        """

        values = {
            "id": uuid4(),
            "idempotency_key": idempotency_key,
            "request_digest": request_digest,
            "state": "activating",
            "term_id": term_id,
        }
        dialect = session.get_bind().dialect.name
        inserted_id: UUID | None = None
        statement: Any
        if dialect == "sqlite":
            statement = sqlite_insert(AgentSetupReceipt).values(**values)
            statement = statement.on_conflict_do_nothing(
                index_elements=[AgentSetupReceipt.idempotency_key]
            )
            result = await session.execute(statement.returning(AgentSetupReceipt.id))
            inserted_id = result.scalar_one_or_none()
        elif dialect == "postgresql":
            statement = postgresql_insert(AgentSetupReceipt).values(**values)
            statement = statement.on_conflict_do_nothing(
                index_elements=[AgentSetupReceipt.idempotency_key]
            )
            result = await session.execute(statement.returning(AgentSetupReceipt.id))
            inserted_id = result.scalar_one_or_none()
        else:
            # Keep a portable fallback for test/dialect adapters that do not
            # expose an ON CONFLICT builder.  This branch is only entered for
            # dialects without native support.
            candidate_receipt = AgentSetupReceipt(**values)
            try:
                session.add(candidate_receipt)
                await session.flush()
                return candidate_receipt, True
            except IntegrityError:
                await session.rollback()

        receipt: AgentSetupReceipt | None
        if inserted_id is not None:
            receipt = cast(
                AgentSetupReceipt | None,
                await session.get(AgentSetupReceipt, inserted_id),
            )
        else:
            receipt = cast(
                AgentSetupReceipt | None,
                await session.scalar(
                    select(AgentSetupReceipt).where(
                        AgentSetupReceipt.idempotency_key == idempotency_key
                    )
                ),
            )
        if receipt is None:
            # A conflict can only be reported after the winner committed.  A
            # missing row means the dialect violated that contract and must
            # not be treated as a successful claim.
            raise RuntimeError("setup receipt claim disappeared")
        return receipt, inserted_id is not None

    async def record_result(
        self,
        idempotency_key: UUID,
        *,
        state: str,
        binding_id: UUID | None,
        reason_code: str | None,
    ) -> AgentSetupReceipt | None:
        """Persist the public reconcile outcome exactly once."""

        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentSetupReceipt)
                .where(
                    AgentSetupReceipt.idempotency_key == idempotency_key,
                    AgentSetupReceipt.state == "activating",
                )
                .values(
                    state=state,
                    binding_id=binding_id,
                    reason_code=reason_code,
                    updated_at=observed_at,
                )
                .returning(AgentSetupReceipt)
            )
            receipt = result.scalar_one_or_none()
            if receipt is None:
                receipt = await session.scalar(
                    select(AgentSetupReceipt).where(
                        AgentSetupReceipt.idempotency_key == idempotency_key
                    )
                )
            await session.commit()
            return receipt


class AgentProfileRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        display_name: str,
        backend_kind: str,
        config: str,
    ) -> AgentProfile:
        async with self._sessions() as session:
            profile = AgentProfile(
                display_name=display_name,
                backend_kind=backend_kind,
                config=config,
            )
            session.add(profile)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise AgentProfileNameConflict from exc
            return profile

    async def get_by_id(self, profile_id: UUID) -> AgentProfile | None:
        async with self._sessions() as session:
            return await session.get(AgentProfile, profile_id)

    async def list(self) -> list[AgentProfile]:
        async with self._sessions() as session:
            rows = await session.scalars(select(AgentProfile).order_by(AgentProfile.created_at))
            return list(rows)

    async def rename(self, profile_id: UUID, display_name: str) -> AgentProfile | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentProfile)
                .where(AgentProfile.id == profile_id)
                .values(display_name=display_name, updated_at=observed_at)
                .returning(AgentProfile)
            )
            profile = result.scalar_one_or_none()
            await session.commit()
            return profile

    async def delete(self, profile_id: UUID) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                delete(AgentProfile).where(AgentProfile.id == profile_id).returning(AgentProfile.id)
            )
            deleted = result.scalar_one_or_none() is not None
            await session.commit()
            return deleted


class AgentBindingRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        profile_id: UUID,
        term_id: UUID,
        status: str = "disabled",
        runtime_ref: str | None = None,
        runtime_epoch: int | None = None,
        capability_ref: str | None = None,
    ) -> AgentBinding:
        async with self._sessions() as session:
            binding = AgentBinding(
                profile_id=profile_id,
                term_id=term_id,
                status=status,
                runtime_ref=runtime_ref,
                runtime_epoch=runtime_epoch,
                capability_ref=capability_ref,
            )
            session.add(binding)
            await session.commit()
            return binding

    async def get_by_id(self, binding_id: UUID) -> AgentBinding | None:
        async with self._sessions() as session:
            return await session.get(AgentBinding, binding_id)

    async def list_all(self) -> list[AgentBinding]:
        """Return every desired Binding for startup/periodic reconciliation."""

        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentBinding).order_by(
                    AgentBinding.created_at,
                    AgentBinding.id,
                )
            )
            return list(rows)

    async def get_by_runtime_ref(self, runtime_ref: str) -> AgentBinding | None:
        """Latest binding provisioned for a runtime ref (epoch resolution)."""
        async with self._sessions() as session:
            binding: AgentBinding | None = await session.scalar(
                select(AgentBinding)
                .where(AgentBinding.runtime_ref == runtime_ref)
                .order_by(AgentBinding.created_at.desc())
                .limit(1)
            )
            return binding

    async def list_for_term(self, term_id: UUID) -> list[AgentBinding]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentBinding)
                .where(AgentBinding.term_id == term_id)
                .order_by(AgentBinding.created_at)
            )
            return list(rows)

    async def list_for_profile(self, profile_id: UUID) -> list[AgentBinding]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AgentBinding)
                .where(AgentBinding.profile_id == profile_id)
                .order_by(AgentBinding.created_at)
            )
            return list(rows)

    async def active_binding_for(self, profile_id: UUID, term_id: UUID) -> AgentBinding | None:
        async with self._sessions() as session:
            binding: AgentBinding | None = await session.scalar(
                select(AgentBinding)
                .where(
                    AgentBinding.profile_id == profile_id,
                    AgentBinding.term_id == term_id,
                    AgentBinding.status.in_(_ACTIVE_BINDING_STATES),
                )
                .order_by(AgentBinding.created_at.desc())
                .limit(1)
            )
            return binding

    async def set_status(
        self,
        binding_id: UUID,
        status: str,
        *,
        expected_status: str | None = None,
        advance_runtime_epoch: bool = False,
    ) -> AgentBinding | None:
        observed_at = datetime.now(UTC)
        conditions = [AgentBinding.id == binding_id]
        if expected_status is not None:
            conditions.append(AgentBinding.status == expected_status)
        values: dict[str, object] = {
            "status": status,
            "updated_at": observed_at,
        }
        if advance_runtime_epoch:
            # Closing an open binding invalidates every epoch-bound AgentToken.
            # Repeating a closed-state patch is idempotent and nullable,
            # not-yet-provisioned runtime epochs stay null.
            values["runtime_epoch"] = case(
                (
                    ~AgentBinding.status.in_(("revoked", "disabled")),
                    AgentBinding.runtime_epoch + 1,
                ),
                else_=AgentBinding.runtime_epoch,
            )
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentBinding).where(*conditions).values(**values).returning(AgentBinding)
            )
            binding = result.scalar_one_or_none()
            await session.commit()
            return binding

    async def update_runtime(
        self,
        binding_id: UUID,
        *,
        runtime_ref: str,
        runtime_epoch: int,
        capability_ref: str,
    ) -> AgentBinding | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentBinding)
                .where(AgentBinding.id == binding_id)
                .values(
                    runtime_ref=runtime_ref,
                    runtime_epoch=runtime_epoch,
                    capability_ref=capability_ref,
                    updated_at=observed_at,
                )
                .returning(AgentBinding)
            )
            binding = result.scalar_one_or_none()
            await session.commit()
            return binding

    async def update_desired_runtime(
        self,
        binding_id: UUID,
        runtime_ref: str,
        capability_ref: str,
        expected_revision: int,
        rotate_epoch: bool,
    ) -> AgentBinding | None:
        """Atomically replace desired runtime configuration at one revision.

        Runtime/capability identity is authority-bearing.  A caller that does
        not request an epoch rotation may only advance the configuration
        revision while retaining the exact existing identity (for example, a
        model-only Profile change).  The revision predicate also makes a
        retry of a successful authority rotation a no-op.
        """

        if not runtime_ref or len(runtime_ref) > 128:
            raise ValueError("runtime_ref must be between 1 and 128 characters")
        if not capability_ref or len(capability_ref) > 128:
            raise ValueError("capability_ref must be between 1 and 128 characters")

        observed_at = datetime.now(UTC)
        conditions = [
            AgentBinding.id == binding_id,
            AgentBinding.config_revision == expected_revision,
            AgentBinding.status != "revoked",
        ]
        if not rotate_epoch:
            # These SQL predicates reject an authority-bearing identity change
            # in the same atomic statement; no read/check/write window exists.
            conditions.extend(
                (
                    AgentBinding.runtime_ref == runtime_ref,
                    AgentBinding.capability_ref == capability_ref,
                )
            )

        values: dict[str, object] = {
            "runtime_ref": runtime_ref,
            "capability_ref": capability_ref,
            "config_revision": AgentBinding.config_revision + 1,
            "updated_at": observed_at,
        }
        if rotate_epoch:
            values["runtime_epoch"] = func.coalesce(AgentBinding.runtime_epoch, 0) + 1

        async with self._sessions() as session:
            result = await session.execute(
                update(AgentBinding).where(*conditions).values(**values).returning(AgentBinding)
            )
            binding = result.scalar_one_or_none()
            await session.commit()
            return binding

    async def delete(self, binding_id: UUID) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                delete(AgentBinding).where(AgentBinding.id == binding_id).returning(AgentBinding.id)
            )
            deleted = result.scalar_one_or_none() is not None
            await session.commit()
            return deleted


class AgentMemoryScopeRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get_for_binding(self, binding_id: UUID) -> AgentMemoryScope | None:
        async with self._sessions() as session:
            scope: AgentMemoryScope | None = await session.scalar(
                select(AgentMemoryScope).where(AgentMemoryScope.binding_id == binding_id)
            )
            return scope

    async def create(
        self,
        *,
        binding_id: UUID,
        term_id: UUID,
        profile_id: UUID,
        byte_quota: int,
        count_quota: int,
    ) -> AgentMemoryScope:
        async with self._sessions() as session:
            scope = AgentMemoryScope(
                binding_id=binding_id,
                term_id=term_id,
                profile_id=profile_id,
                byte_quota=byte_quota,
                count_quota=count_quota,
            )
            session.add(scope)
            await session.commit()
            return scope

    async def update_quota(
        self,
        scope_id: UUID,
        *,
        byte_quota: int,
        count_quota: int,
    ) -> AgentMemoryScope | None:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentMemoryScope)
                .where(AgentMemoryScope.id == scope_id)
                .values(
                    byte_quota=byte_quota,
                    count_quota=count_quota,
                    updated_at=observed_at,
                )
                .returning(AgentMemoryScope)
            )
            scope = result.scalar_one_or_none()
            await session.commit()
            return scope

    async def record_usage(
        self,
        scope_id: UUID,
        *,
        delta_bytes: int = 0,
        delta_count: int = 0,
    ) -> AgentMemoryScope | None:
        """Atomically adjust the live byte/count usage counters."""
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentMemoryScope)
                .where(AgentMemoryScope.id == scope_id)
                .values(
                    current_bytes=AgentMemoryScope.current_bytes + delta_bytes,
                    current_count=AgentMemoryScope.current_count + delta_count,
                    updated_at=observed_at,
                )
                .returning(AgentMemoryScope)
            )
            scope = result.scalar_one_or_none()
            await session.commit()
            return scope

    async def increment_usage(
        self,
        scope_id: UUID,
        *,
        delta_bytes: int = 0,
        delta_count: int = 0,
    ) -> AgentMemoryScope | None:
        """Alias for :meth:`record_usage`."""
        return await self.record_usage(scope_id, delta_bytes=delta_bytes, delta_count=delta_count)


class AgentProviderDisclosureAcceptanceRepository:
    """Append-only provider disclosure acceptance history.

    Disclosure facts are inserted once and are never rewritten.  Revocation
    only stamps ``revoked_at`` so the original consent record remains
    auditable.  Deliberately, this API has no provider credential parameter.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        disclosure_fingerprint: str,
        provider_id: str,
        model_id: str,
        endpoint_origin: str,
        region: str,
        retention_terms: str,
        retention_version: str,
        no_training: bool,
        policy_version: str,
        accepted_at: datetime,
        accepted_auth_epoch: int,
        actor_kind: str,
        actor_ref: str,
    ) -> AgentProviderDisclosureAcceptance:
        async with self._sessions() as session:
            acceptance = AgentProviderDisclosureAcceptance(
                binding_id=binding_id,
                disclosure_fingerprint=disclosure_fingerprint,
                provider_id=provider_id,
                model_id=model_id,
                endpoint_origin=endpoint_origin,
                region=region,
                retention_terms=retention_terms,
                retention_version=retention_version,
                no_training=no_training,
                policy_version=policy_version,
                accepted_at=accepted_at,
                accepted_auth_epoch=accepted_auth_epoch,
                actor_kind=actor_kind,
                actor_ref=actor_ref,
            )
            session.add(acceptance)
            await session.commit()
            return acceptance

    async def get_current(
        self,
        binding_id: UUID,
        disclosure_fingerprint: str,
    ) -> AgentProviderDisclosureAcceptance | None:
        async with self._sessions() as session:
            acceptance: AgentProviderDisclosureAcceptance | None = await session.scalar(
                select(AgentProviderDisclosureAcceptance)
                .where(
                    AgentProviderDisclosureAcceptance.binding_id == binding_id,
                    AgentProviderDisclosureAcceptance.disclosure_fingerprint
                    == disclosure_fingerprint,
                    AgentProviderDisclosureAcceptance.revoked_at.is_(None),
                )
                .order_by(
                    AgentProviderDisclosureAcceptance.accepted_at.desc(),
                    AgentProviderDisclosureAcceptance.id.desc(),
                )
                .limit(1)
            )
            return acceptance

    async def revoke_all_current(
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
                    update(AgentProviderDisclosureAcceptance)
                    .where(
                        AgentProviderDisclosureAcceptance.binding_id == binding_id,
                        AgentProviderDisclosureAcceptance.revoked_at.is_(None),
                    )
                    .values(revoked_at=observed_at)
                ),
            )
            await session.commit()
            return int(result.rowcount or 0)
