"""Core Control Plane repository bundle."""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.models import (
    AuthChallenge,
    AuthToken,
    EnrollmentToken,
    OAuthAuthorization,
    TotpSetup,
)

from .audit import AuditRepository, AuthAuditRepository
from .auth import AuthChallengeRepository, AuthStateRepository, TotpSetupRepository
from .clients import AuthTokenRepository, NativeClientRepository
from .enrollment import EnrollmentRepository
from .installations import InstallationRepository
from .instances import InstanceRepository
from .oauth import OAuthAuthorizationRepository


class RepositoryBundle:
    """Core Control Plane repositories (excludes feature-plugin persistence)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self.enrollments = EnrollmentRepository(sessions)
        self.installations = InstallationRepository(sessions)
        self.instances = InstanceRepository(sessions)
        self.audit = AuditRepository(sessions)
        self.auth_state = AuthStateRepository(sessions)
        self.totp_setups = TotpSetupRepository(sessions)
        self.auth_challenges = AuthChallengeRepository(sessions)
        self.native_clients = NativeClientRepository(sessions)
        self.oauth_authorizations = OAuthAuthorizationRepository(sessions)
        self.auth_tokens = AuthTokenRepository(sessions)
        self.auth_audit = AuthAuditRepository(sessions)

    async def purge_core_expired(self, *, now: datetime) -> dict[str, int]:
        """Purge core-owned expiring rows; native clients are retained forever."""
        counts: dict[str, int] = {}
        async with self._sessions() as session:
            # ``auth_tokens.parent_token_id`` is a self-referencing foreign key
            # without an ON DELETE action.  Unlink expired parents first.
            await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.parent_token_id.in_(
                        select(AuthToken.id).where(AuthToken.expires_at < now)
                    )
                )
                .values(parent_token_id=None)
            )
            for name, model in (
                ("enrollment_tokens", EnrollmentToken),
                ("auth_tokens", AuthToken),
                ("totp_setups", TotpSetup),
                ("auth_challenges", AuthChallenge),
                ("oauth_authorizations", OAuthAuthorization),
            ):
                result = cast(
                    CursorResult[Any],
                    await session.execute(delete(model).where(model.expires_at < now)),
                )
                counts[name] = int(result.rowcount or 0)
            await session.commit()
        return counts

    async def purge_expired(self, *, now: datetime) -> dict[str, int]:
        """Delete core rows past their expiry."""
        return await self.purge_core_expired(now=now)
