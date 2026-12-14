"""Computer installation repository."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.models import Installation, Instance


class InstallationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        token_hash: str,
        *,
        hostname: str | None = None,
        display_name: str | None = None,
        platform: str | None = None,
        client_version: str | None = None,
    ) -> Installation:
        async with self._sessions() as session:
            installation = Installation(
                token_hash=token_hash,
                hostname=hostname,
                display_name=display_name or hostname or "Computer",
                platform=platform,
                client_version=client_version,
            )
            session.add(installation)
            await session.commit()
            return installation

    async def get(self, installation_id: UUID) -> Installation | None:
        async with self._sessions() as session:
            return await session.get(Installation, installation_id)

    async def get_by_token_hash(self, token_hash: str) -> Installation | None:
        async with self._sessions() as session:
            installation: Installation | None = await session.scalar(
                select(Installation).where(
                    Installation.token_hash == token_hash,
                    Installation.revoked_at.is_(None),
                )
            )
            return installation

    async def list_all(self) -> list[Installation]:
        async with self._sessions() as session:
            result = await session.scalars(
                select(Installation)
                .where(Installation.revoked_at.is_(None))
                .order_by(Installation.created_at)
            )
            return list(result)

    async def rename(self, installation_id: UUID, display_name: str) -> Installation | None:
        async with self._sessions() as session:
            installation = await session.get(Installation, installation_id)
            if installation is None:
                return None
            installation.display_name = display_name
            await session.commit()
            return installation

    async def delete(self, installation_id: UUID, *, now: datetime | None = None) -> bool:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            installation = await session.scalar(
                select(Installation).where(
                    Installation.id == installation_id,
                    Installation.revoked_at.is_(None),
                )
            )
            if installation is None:
                return False
            installation.revoked_at = observed_at
            await session.execute(
                delete(Instance).where(Instance.installation_id == installation_id)
            )
            await session.commit()
            return True
