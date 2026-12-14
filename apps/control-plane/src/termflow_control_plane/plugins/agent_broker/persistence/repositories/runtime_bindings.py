"""Observed runtime binding state repository."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import exists, literal, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.plugins.agent_broker.persistence.models import (
    AgentBinding,
    AgentProviderDisclosureAcceptance,
    AgentRuntimeBinding,
)


class AgentRuntimeBindingRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def upsert(
        self,
        *,
        binding_id: UUID,
        runtime_ref: str,
        runtime_epoch: int,
        readiness: str = "not_ready",
    ) -> AgentRuntimeBinding:
        if readiness == "ready":
            raise ValueError("ready may only be written by compare_and_set_ready")
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            runtime = await session.scalar(
                select(AgentRuntimeBinding).where(
                    AgentRuntimeBinding.binding_id == binding_id,
                )
            )
            if runtime is None:
                runtime = AgentRuntimeBinding(
                    binding_id=binding_id,
                    runtime_ref=runtime_ref,
                    runtime_epoch=runtime_epoch,
                    readiness=readiness,
                )
                session.add(runtime)
            else:
                runtime.runtime_ref = runtime_ref
                runtime.runtime_epoch = runtime_epoch
                runtime.readiness = readiness
                runtime.updated_at = observed_at
            await session.commit()
            return runtime

    async def get_by_binding(self, binding_id: UUID) -> AgentRuntimeBinding | None:
        async with self._sessions() as session:
            runtime: AgentRuntimeBinding | None = await session.scalar(
                select(AgentRuntimeBinding).where(AgentRuntimeBinding.binding_id == binding_id)
            )
            return runtime

    async def set_readiness(
        self, runtime_binding_id: UUID, readiness: str
    ) -> AgentRuntimeBinding | None:
        if readiness == "ready":
            raise ValueError("ready may only be written by compare_and_set_ready")
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(AgentRuntimeBinding.id == runtime_binding_id)
                .values(readiness=readiness, updated_at=observed_at)
                .returning(AgentRuntimeBinding)
            )
            runtime = result.scalar_one_or_none()
            await session.commit()
            return runtime

    async def mark_reconciling(
        self,
        binding_id: UUID,
        expected_revision: int,
        fingerprint: str,
    ) -> AgentRuntimeBinding | None:
        """Conditionally upsert one reconciling row for an enabled Binding.

        The dialect-native conflict clause makes concurrent first reconcile
        attempts converge on the unique ``binding_id`` row.  Both the INSERT
        source and the conflict UPDATE re-check enabled state and revision in
        the database.  Applied runtime identity columns are intentionally
        absent from the update set.
        """

        observed_at = datetime.now(UTC)
        desired_matches = exists(
            select(AgentBinding.id).where(
                AgentBinding.id == binding_id,
                AgentBinding.status.in_(("enabled", "pending", "ready")),
                AgentBinding.config_revision == expected_revision,
            )
        )
        insert_columns = (
            "id",
            "binding_id",
            "readiness",
            "reason_code",
            "config_fingerprint",
            "transition_started_at",
            "provider_readiness",
            "created_at",
            "updated_at",
        )
        source = select(
            literal(uuid4(), type_=AgentRuntimeBinding.id.type),
            AgentBinding.id,
            literal("reconciling"),
            literal(None, type_=AgentRuntimeBinding.reason_code.type),
            literal(fingerprint),
            literal(observed_at, type_=AgentRuntimeBinding.transition_started_at.type),
            literal("configured_unverified"),
            literal(observed_at, type_=AgentRuntimeBinding.created_at.type),
            literal(observed_at, type_=AgentRuntimeBinding.updated_at.type),
        ).where(
            AgentBinding.id == binding_id,
            AgentBinding.status.in_(("enabled", "pending", "ready")),
            AgentBinding.config_revision == expected_revision,
        )

        async with self._sessions() as session:
            bind = session.get_bind()
            statement: Any
            if bind.dialect.name == "sqlite":
                statement = sqlite_insert(AgentRuntimeBinding).from_select(
                    insert_columns,
                    source,
                )
            elif bind.dialect.name == "postgresql":
                statement = postgresql_insert(AgentRuntimeBinding).from_select(
                    insert_columns,
                    source,
                )
            else:
                raise RuntimeError("unsupported database dialect for runtime upsert")
            statement = statement.on_conflict_do_update(
                index_elements=[AgentRuntimeBinding.binding_id],
                set_={
                    "readiness": "reconciling",
                    "reason_code": None,
                    "config_fingerprint": fingerprint,
                    "transition_started_at": observed_at,
                    "provider_readiness": "configured_unverified",
                    "provider_verified_revision": None,
                    "provider_last_checked_at": None,
                    "provider_reason_code": None,
                    "updated_at": observed_at,
                },
                where=desired_matches,
            ).returning(AgentRuntimeBinding)
            result = await session.execute(statement)
            runtime = result.scalar_one_or_none()
            await session.commit()
            return runtime

    async def compare_and_set_ready(
        self,
        binding_id: UUID,
        expected_revision: int,
        fingerprint: str,
        observed_epoch: int,
    ) -> bool:
        """Publish observed ready state through one final atomic CAS."""

        observed_at = datetime.now(UTC)
        desired_matches = exists(
            select(AgentBinding.id).where(
                AgentBinding.id == binding_id,
                AgentBinding.status.in_(("enabled", "pending", "ready")),
                AgentBinding.config_revision == expected_revision,
                AgentBinding.runtime_epoch == observed_epoch,
                AgentBinding.runtime_ref.is_not(None),
                AgentBinding.capability_ref.is_not(None),
            )
        )
        disclosure_matches = exists(
            select(AgentProviderDisclosureAcceptance.id).where(
                AgentProviderDisclosureAcceptance.binding_id == binding_id,
                AgentProviderDisclosureAcceptance.disclosure_fingerprint == fingerprint,
                AgentProviderDisclosureAcceptance.revoked_at.is_(None),
            )
        )
        desired_runtime_ref = (
            select(AgentBinding.runtime_ref).where(AgentBinding.id == binding_id).scalar_subquery()
        )
        desired_capability_ref = (
            select(AgentBinding.capability_ref)
            .where(AgentBinding.id == binding_id)
            .scalar_subquery()
        )

        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(
                    AgentRuntimeBinding.binding_id == binding_id,
                    AgentRuntimeBinding.readiness == "reconciling",
                    AgentRuntimeBinding.config_fingerprint == fingerprint,
                    desired_matches,
                    disclosure_matches,
                )
                .values(
                    readiness="ready",
                    reason_code=None,
                    observed_runtime_ref=desired_runtime_ref,
                    observed_runtime_epoch=observed_epoch,
                    observed_capability_ref=desired_capability_ref,
                    applied_revision=expected_revision,
                    last_health_at=observed_at,
                    updated_at=observed_at,
                )
                .returning(AgentRuntimeBinding.id)
            )
            changed = result.scalar_one_or_none() is not None
            await session.commit()
            return changed

    async def compare_and_set_provider_verified(
        self,
        binding_id: UUID,
        expected_revision: int,
        *,
        fingerprint: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Record one successful provider response for the current revision.

        Runtime readiness and provider readiness are deliberately independent.
        This CAS only succeeds when the desired Binding and the observed
        runtime still point at ``expected_revision``.  A late event from a
        stopped pipeline therefore cannot certify a newer configuration.
        """

        observed_at = now or datetime.now(UTC)
        desired_matches = exists(
            select(AgentBinding.id).where(
                AgentBinding.id == binding_id,
                AgentBinding.status.in_(("enabled", "pending", "ready")),
                AgentBinding.config_revision == expected_revision,
            )
        )
        conditions = [
            AgentRuntimeBinding.binding_id == binding_id,
            AgentRuntimeBinding.readiness == "ready",
            AgentRuntimeBinding.applied_revision == expected_revision,
            desired_matches,
        ]
        if fingerprint is not None:
            conditions.append(AgentRuntimeBinding.config_fingerprint == fingerprint)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(*conditions)
                .values(
                    provider_readiness="verified",
                    provider_verified_revision=expected_revision,
                    provider_last_checked_at=observed_at,
                    provider_reason_code=None,
                    updated_at=observed_at,
                )
                .returning(AgentRuntimeBinding.id)
            )
            changed = result.scalar_one_or_none() is not None
            await session.commit()
            return changed

    async def mark_provider_verified(
        self,
        binding_id: UUID,
        expected_revision: int,
        *,
        fingerprint: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Compatibility/readability alias for the provider verification CAS."""

        return await self.compare_and_set_provider_verified(
            binding_id,
            expected_revision,
            fingerprint=fingerprint,
            now=now,
        )

    async def compare_and_set_provider_failed(
        self,
        binding_id: UUID,
        expected_revision: int,
        reason_code: str,
        *,
        fingerprint: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Record a classified provider rejection without storing its detail."""

        if reason_code not in {"provider_auth_failed", "provider_model_rejected"}:
            raise ValueError("unsupported provider failure reason")
        observed_at = now or datetime.now(UTC)
        desired_matches = exists(
            select(AgentBinding.id).where(
                AgentBinding.id == binding_id,
                AgentBinding.status.in_(("enabled", "pending", "ready")),
                AgentBinding.config_revision == expected_revision,
            )
        )
        conditions = [
            AgentRuntimeBinding.binding_id == binding_id,
            AgentRuntimeBinding.applied_revision == expected_revision,
            desired_matches,
        ]
        if fingerprint is not None:
            conditions.append(AgentRuntimeBinding.config_fingerprint == fingerprint)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(*conditions)
                .values(
                    provider_readiness="failed",
                    provider_verified_revision=None,
                    provider_last_checked_at=observed_at,
                    provider_reason_code=reason_code,
                    updated_at=observed_at,
                )
                .returning(AgentRuntimeBinding.id)
            )
            changed = result.scalar_one_or_none() is not None
            await session.commit()
            return changed

    async def mark_provider_failed(
        self,
        binding_id: UUID,
        expected_revision: int,
        reason_code: str,
        *,
        fingerprint: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Compatibility/readability alias for the provider failure CAS."""

        return await self.compare_and_set_provider_failed(
            binding_id,
            expected_revision,
            reason_code,
            fingerprint=fingerprint,
            now=now,
        )

    async def mark_unavailable(
        self,
        binding_id: UUID,
        readiness: str,
        reason_code: str | None,
    ) -> AgentRuntimeBinding | None:
        if readiness == "ready":
            raise ValueError("ready may only be written by compare_and_set_ready")
        if readiness not in {"unprovisioned", "not_ready", "blocked", "disabled"}:
            raise ValueError("unsupported unavailable readiness")

        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(AgentRuntimeBinding.binding_id == binding_id)
                .values(
                    readiness=readiness,
                    reason_code=reason_code,
                    updated_at=observed_at,
                )
                .returning(AgentRuntimeBinding)
            )
            runtime = result.scalar_one_or_none()
            await session.commit()
            return runtime

    async def record_health(
        self,
        runtime_binding_id: UUID,
        *,
        now: datetime | None = None,
    ) -> AgentRuntimeBinding | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AgentRuntimeBinding)
                .where(AgentRuntimeBinding.id == runtime_binding_id)
                .values(last_health_at=observed_at, updated_at=observed_at)
                .returning(AgentRuntimeBinding)
            )
            runtime = result.scalar_one_or_none()
            await session.commit()
            return runtime
