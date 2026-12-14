"""Term instance repository."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.models import Installation, Instance

from .common import InstallationRevoked, InstanceOwnershipError


class InstanceRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def register_or_rotate(
        self,
        instance_id: UUID,
        installation_id: UUID,
        name: str,
        token_hash: str,
    ) -> Instance:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            installation = await session.get(Installation, installation_id)
            if installation is None or installation.revoked_at is not None:
                raise InstallationRevoked(str(installation_id))
            instance = await session.get(Instance, instance_id)
            if instance is None:
                instance = Instance(
                    id=instance_id,
                    installation_id=installation_id,
                    name=name,
                    token_hash=token_hash,
                    last_seen_at=observed_at,
                )
                session.add(instance)
            elif instance.installation_id != installation_id:
                raise InstanceOwnershipError(str(instance_id))
            else:
                instance.name = name
                instance.token_hash = token_hash
                instance.revoked_at = None
                instance.last_seen_at = observed_at
            await session.execute(
                update(Installation)
                .where(Installation.id == installation_id)
                .values(last_seen_at=observed_at)
            )
            await session.commit()
            return instance

    async def touch(self, instance_id: UUID, *, now: datetime | None = None) -> None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            instance = await session.get(Instance, instance_id)
            if instance is None:
                return
            instance.last_seen_at = observed_at
            await session.execute(
                update(Installation)
                .where(Installation.id == instance.installation_id)
                .values(last_seen_at=observed_at)
            )
            await session.commit()

    async def get(self, instance_id: UUID) -> Instance | None:
        async with self._sessions() as session:
            return await session.get(Instance, instance_id)

    async def delete(self, instance_id: UUID) -> bool:
        async with self._sessions() as session:
            instance = await session.get(Instance, instance_id)
            if instance is None:
                return False
            await session.delete(instance)
            await session.commit()
            return True

    async def get_by_token_hash(self, token_hash: str) -> Instance | None:
        async with self._sessions() as session:
            instance: Instance | None = await session.scalar(
                select(Instance).where(
                    Instance.token_hash == token_hash,
                    Instance.revoked_at.is_(None),
                )
            )
            return instance

    async def list_all(self) -> list[Instance]:
        async with self._sessions() as session:
            result = await session.scalars(select(Instance).order_by(Instance.created_at))
            return list(result)

    async def list_for_installation(self, installation_id: UUID) -> list[Instance]:
        async with self._sessions() as session:
            result = await session.scalars(
                select(Instance)
                .where(
                    Instance.installation_id == installation_id,
                    Instance.revoked_at.is_(None),
                )
                .order_by(Instance.created_at)
            )
            return list(result)

    async def rename(self, instance_id: UUID, name: str) -> Instance | None:
        async with self._sessions() as session:
            instance = await session.get(Instance, instance_id)
            if instance is None:
                return None
            instance.name = name
            instance.last_seen_at = datetime.now(UTC)
            await session.commit()
            return instance

    async def update_from_topology(
        self,
        instance_id: UUID,
        session_name: str,
        *,
        now: datetime | None = None,
    ) -> None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            instance = await session.get(Instance, instance_id)
            if instance is None:
                return
            instance.name = session_name
            instance.last_seen_at = observed_at
            await session.execute(
                update(Installation)
                .where(Installation.id == instance.installation_id)
                .values(last_seen_at=observed_at)
            )
            await session.commit()
