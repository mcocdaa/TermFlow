"""Enrollment token repository."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.models import EnrollmentToken

from .common import ConsumedEnrollment


class EnrollmentRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        token_hash: str,
        expires_at: datetime,
        *,
        display_name: str | None = None,
    ) -> EnrollmentToken:
        async with self._sessions() as session:
            enrollment = EnrollmentToken(
                token_hash=token_hash,
                display_name=display_name,
                expires_at=expires_at,
            )
            session.add(enrollment)
            await session.commit()
            return enrollment

    async def consume(
        self,
        token_hash: str,
        *,
        now: datetime | None = None,
    ) -> ConsumedEnrollment | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(EnrollmentToken)
                .where(
                    EnrollmentToken.token_hash == token_hash,
                    EnrollmentToken.used_at.is_(None),
                    EnrollmentToken.expires_at > observed_at,
                )
                .values(used_at=observed_at)
                .returning(EnrollmentToken.id, EnrollmentToken.display_name)
            )
            consumed = result.one_or_none()
            await session.commit()
            if consumed is None:
                return None
            return ConsumedEnrollment(id=consumed[0], display_name=consumed[1])
