"""Core authentication state, TOTP setup, and auth challenge repositories."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.auth.secret_box import EncryptedSecret
from termflow_control_plane.persistence.models import (
    AuthAuditEvent,
    AuthChallenge,
    AuthenticationState,
    AuthToken,
    OAuthAuthorization,
    TotpSetup,
)

from .common import digest_secret


class AuthStateRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._cached_epoch: int | None = None
        self._cached_epoch_at: float = 0.0

    def cached_epoch(self, *, ttl_seconds: float = 1.0) -> int | None:
        if (
            self._cached_epoch is not None
            and (time.monotonic() - self._cached_epoch_at) < ttl_seconds
        ):
            return self._cached_epoch
        return None

    async def get(self) -> AuthenticationState:
        async with self._sessions() as session:
            state = await session.get(AuthenticationState, 1)
            if state is None:
                raise RuntimeError("authentication state singleton is missing")
            self._cached_epoch = int(state.epoch)
            self._cached_epoch_at = time.monotonic()
            return state

    async def configure_totp(
        self,
        encrypted: EncryptedSecret,
        counter: int,
        *,
        expected_epoch: int,
        expected_generation: int,
        enabled: bool,
    ) -> bool:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(
                    AuthenticationState.id == 1,
                    AuthenticationState.epoch == expected_epoch,
                    AuthenticationState.totp_generation == expected_generation,
                )
                .values(
                    totp_ciphertext=encrypted.ciphertext,
                    totp_nonce=encrypted.nonce,
                    totp_key_version=encrypted.key_version,
                    totp_aad_version=encrypted.aad_version,
                    totp_enabled_at=observed_at if enabled else None,
                    totp_last_accepted_counter=counter,
                    totp_generation=AuthenticationState.totp_generation + 1,
                    updated_at=observed_at,
                )
                .returning(AuthenticationState.id)
            )
            updated = result.scalar_one_or_none() is not None
            await session.commit()
            return updated

    async def enable_totp_protection(
        self,
        counter: int,
        *,
        expected_epoch: int,
        expected_generation: int,
    ) -> bool:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(
                    AuthenticationState.id == 1,
                    AuthenticationState.epoch == expected_epoch,
                    AuthenticationState.totp_generation == expected_generation,
                    AuthenticationState.totp_ciphertext.is_not(None),
                    AuthenticationState.totp_nonce.is_not(None),
                    AuthenticationState.totp_key_version.is_not(None),
                    AuthenticationState.totp_aad_version.is_not(None),
                    AuthenticationState.totp_enabled_at.is_(None),
                    or_(
                        AuthenticationState.totp_last_accepted_counter.is_(None),
                        AuthenticationState.totp_last_accepted_counter < counter,
                    ),
                )
                .values(
                    totp_enabled_at=observed_at,
                    totp_last_accepted_counter=counter,
                    totp_generation=AuthenticationState.totp_generation + 1,
                    updated_at=observed_at,
                )
                .returning(AuthenticationState.id)
            )
            enabled_now = result.scalar_one_or_none() is not None
            await session.commit()
            return enabled_now

    async def disable_totp_protection(
        self,
        *,
        expected_epoch: int,
        expected_generation: int,
    ) -> bool:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(
                    AuthenticationState.id == 1,
                    AuthenticationState.epoch == expected_epoch,
                    AuthenticationState.totp_generation == expected_generation,
                    AuthenticationState.totp_enabled_at.is_not(None),
                )
                .values(
                    totp_enabled_at=None,
                    totp_generation=AuthenticationState.totp_generation + 1,
                    updated_at=observed_at,
                )
                .returning(AuthenticationState.id)
            )
            disabled = result.scalar_one_or_none() is not None
            await session.commit()
            return disabled

    async def accept_totp_counter(
        self,
        counter: int,
        *,
        epoch: int,
        generation: int,
    ) -> bool:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(
                    AuthenticationState.id == 1,
                    AuthenticationState.epoch == epoch,
                    AuthenticationState.totp_generation == generation,
                    AuthenticationState.totp_ciphertext.is_not(None),
                    AuthenticationState.totp_nonce.is_not(None),
                    AuthenticationState.totp_key_version.is_not(None),
                    AuthenticationState.totp_aad_version.is_not(None),
                    or_(
                        AuthenticationState.totp_last_accepted_counter.is_(None),
                        AuthenticationState.totp_last_accepted_counter < counter,
                    ),
                )
                .values(totp_last_accepted_counter=counter, updated_at=observed_at)
                .returning(AuthenticationState.id)
            )
            accepted = result.scalar_one_or_none() is not None
            await session.commit()
            return accepted

    async def rotate_credentials(
        self,
        *,
        audit_source_digest: str | None = None,
    ) -> int:
        """Revoke every Web, native, and CLI credential without clearing TOTP.

        Bumps the persisted epoch exactly like `reset_and_increment_epoch` but
        leaves the TOTP seed intact so rotation does not force re-enrollment.
        """

        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(AuthenticationState.id == 1)
                .values(
                    epoch=AuthenticationState.epoch + 1,
                    updated_at=observed_at,
                )
                .returning(AuthenticationState.epoch)
            )
            epoch = result.scalar_one_or_none()
            if epoch is None:
                raise RuntimeError("authentication state singleton is missing")
            await session.execute(
                update(AuthChallenge)
                .where(AuthChallenge.completed_at.is_(None))
                .values(completed_at=observed_at)
            )
            await session.execute(
                update(AuthToken)
                .where(AuthToken.revoked_at.is_(None))
                .values(revoked_at=observed_at)
            )
            await session.execute(
                update(OAuthAuthorization)
                .where(OAuthAuthorization.consumed_at.is_(None))
                .values(consumed_at=observed_at)
            )
            session.add(
                AuthAuditEvent(
                    operation="auth.rotate",
                    result="rotated",
                    source_digest=audit_source_digest or digest_secret("local-control-plane"),
                    created_at=observed_at,
                )
            )
            await session.commit()
            self._cached_epoch = int(epoch)
            self._cached_epoch_at = time.monotonic()
            return int(epoch)

    async def reset_and_increment_epoch(
        self,
        *,
        audit_source_digest: str | None = None,
    ) -> int:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthenticationState)
                .where(AuthenticationState.id == 1)
                .values(
                    epoch=AuthenticationState.epoch + 1,
                    totp_ciphertext=None,
                    totp_nonce=None,
                    totp_key_version=None,
                    totp_aad_version=None,
                    totp_enabled_at=None,
                    totp_last_accepted_counter=None,
                    totp_generation=AuthenticationState.totp_generation + 1,
                    updated_at=observed_at,
                )
                .returning(AuthenticationState.epoch)
            )
            epoch = result.scalar_one_or_none()
            if epoch is None:
                raise RuntimeError("authentication state singleton is missing")
            await session.execute(delete(TotpSetup))
            await session.execute(
                update(AuthChallenge)
                .where(AuthChallenge.completed_at.is_(None))
                .values(completed_at=observed_at)
            )
            await session.execute(
                update(AuthToken)
                .where(AuthToken.revoked_at.is_(None))
                .values(revoked_at=observed_at)
            )
            await session.execute(
                update(OAuthAuthorization)
                .where(OAuthAuthorization.consumed_at.is_(None))
                .values(consumed_at=observed_at)
            )
            session.add(
                AuthAuditEvent(
                    operation="auth.reset",
                    result="reset",
                    source_digest=audit_source_digest or digest_secret("local-control-plane"),
                    created_at=observed_at,
                )
            )
            await session.commit()
            self._cached_epoch = int(epoch)
            self._cached_epoch_at = time.monotonic()
            return int(epoch)


class TotpSetupRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        encrypted: EncryptedSecret,
        *,
        expires_at: datetime,
        epoch: int,
    ) -> UUID:
        setup_id = uuid4()
        async with self._sessions() as session:
            session.add(
                TotpSetup(
                    setup_digest=digest_secret(str(setup_id)),
                    secret_ciphertext=encrypted.ciphertext,
                    secret_nonce=encrypted.nonce,
                    secret_key_version=encrypted.key_version,
                    secret_aad_version=encrypted.aad_version,
                    expires_at=expires_at,
                    epoch=epoch,
                )
            )
            await session.commit()
        return setup_id

    async def get_active(
        self,
        setup_id: UUID,
        *,
        epoch: int,
        now: datetime | None = None,
    ) -> EncryptedSecret | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(
                        TotpSetup.secret_ciphertext,
                        TotpSetup.secret_nonce,
                        TotpSetup.secret_key_version,
                        TotpSetup.secret_aad_version,
                    ).where(
                        TotpSetup.setup_digest == digest_secret(str(setup_id)),
                        TotpSetup.epoch == epoch,
                        TotpSetup.expires_at > observed_at,
                        TotpSetup.consumed_at.is_(None),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            return EncryptedSecret(row[0], row[1], row[2], row[3])

    async def consume(
        self,
        setup_id: UUID,
        *,
        epoch: int,
        now: datetime | None = None,
    ) -> EncryptedSecret | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(TotpSetup)
                .where(
                    TotpSetup.setup_digest == digest_secret(str(setup_id)),
                    TotpSetup.epoch == epoch,
                    TotpSetup.expires_at > observed_at,
                    TotpSetup.consumed_at.is_(None),
                )
                .values(consumed_at=observed_at)
                .returning(
                    TotpSetup.secret_ciphertext,
                    TotpSetup.secret_nonce,
                    TotpSetup.secret_key_version,
                    TotpSetup.secret_aad_version,
                )
            )
            row = result.one_or_none()
            await session.commit()
            if row is None:
                return None
            return EncryptedSecret(row[0], row[1], row[2], row[3])


class AuthChallengeRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        kind: str,
        encrypted_context: EncryptedSecret,
        *,
        expires_at: datetime,
        epoch: int,
    ) -> UUID:
        challenge_id = uuid4()
        async with self._sessions() as session:
            session.add(
                AuthChallenge(
                    challenge_digest=digest_secret(str(challenge_id)),
                    kind=kind,
                    context_ciphertext=encrypted_context.ciphertext,
                    context_nonce=encrypted_context.nonce,
                    context_key_version=encrypted_context.key_version,
                    context_aad_version=encrypted_context.aad_version,
                    expires_at=expires_at,
                    epoch=epoch,
                )
            )
            await session.commit()
        return challenge_id

    async def get_active(
        self,
        challenge_id: UUID,
        kind: str,
        *,
        epoch: int,
        now: datetime | None = None,
    ) -> EncryptedSecret | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(
                        AuthChallenge.context_ciphertext,
                        AuthChallenge.context_nonce,
                        AuthChallenge.context_key_version,
                        AuthChallenge.context_aad_version,
                    ).where(
                        AuthChallenge.challenge_digest == digest_secret(str(challenge_id)),
                        AuthChallenge.kind == kind,
                        AuthChallenge.epoch == epoch,
                        AuthChallenge.expires_at > observed_at,
                        AuthChallenge.completed_at.is_(None),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            return EncryptedSecret(row[0], row[1], row[2], row[3])

    async def fail_attempt(
        self,
        challenge_id: UUID,
        maximum: int = 5,
        *,
        now: datetime | None = None,
    ) -> bool:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthChallenge)
                .where(
                    AuthChallenge.challenge_digest == digest_secret(str(challenge_id)),
                    AuthChallenge.completed_at.is_(None),
                    AuthChallenge.expires_at > observed_at,
                    AuthChallenge.attempts < maximum,
                )
                .values(
                    attempts=AuthChallenge.attempts + 1,
                    completed_at=case(
                        (AuthChallenge.attempts + 1 >= maximum, observed_at),
                        else_=AuthChallenge.completed_at,
                    ),
                )
                .returning(AuthChallenge.id)
            )
            updated = result.scalar_one_or_none() is not None
            await session.commit()
            return updated

    async def consume(
        self,
        challenge_id: UUID,
        kind: str,
        *,
        epoch: int,
        now: datetime | None = None,
    ) -> EncryptedSecret | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthChallenge)
                .where(
                    AuthChallenge.challenge_digest == digest_secret(str(challenge_id)),
                    AuthChallenge.kind == kind,
                    AuthChallenge.epoch == epoch,
                    AuthChallenge.expires_at > observed_at,
                    AuthChallenge.completed_at.is_(None),
                )
                .values(completed_at=observed_at)
                .returning(
                    AuthChallenge.context_ciphertext,
                    AuthChallenge.context_nonce,
                    AuthChallenge.context_key_version,
                    AuthChallenge.context_aad_version,
                )
            )
            row = result.one_or_none()
            await session.commit()
            if row is None:
                return None
            return EncryptedSecret(row[0], row[1], row[2], row[3])
