"""Native client and auth token repositories."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.auth.context import as_utc
from termflow_control_plane.persistence.models import (
    AuthenticationState,
    AuthToken,
    NativeClient,
    OAuthAuthorization,
)

from .common import (
    AuthenticationStateChanged,
    NativeClientRevoked,
    RotatedTokenPair,
    _encode_scopes,
    _insert_auth_token,
    digest_secret,
)


class NativeClientRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        display_name: str,
        public_jwk: str,
        key_thumbprint: str,
        platform: str | None,
        scopes: tuple[str, ...],
        client_id: UUID | None = None,
        client_version: str | None = None,
    ) -> NativeClient:
        async with self._sessions() as session:
            client = NativeClient(
                id=client_id or uuid4(),
                display_name=display_name,
                public_jwk=public_jwk,
                key_thumbprint=key_thumbprint,
                platform=platform,
                client_version=client_version,
                scopes=_encode_scopes(scopes),
            )
            session.add(client)
            await session.commit()
            return client

    async def get_or_create(
        self,
        *,
        display_name: str,
        public_jwk: str,
        key_thumbprint: str,
        platform: str | None,
        scopes: tuple[str, ...],
        client_version: str | None = None,
    ) -> NativeClient:
        """Return the stable JKT owner, including across concurrent first authorization.

        A previously revoked client is reactivated: revocation ends existing
        sessions, but the same device key may start a fresh authorization
        flow (kick off, not permanent ban).
        """

        existing = await self.get_by_thumbprint(key_thumbprint)
        if existing is not None:
            if existing.revoked_at is not None:
                return await self.reactivate(existing.id) or existing
            return existing
        try:
            return await self.create(
                display_name=display_name,
                public_jwk=public_jwk,
                key_thumbprint=key_thumbprint,
                platform=platform,
                client_version=client_version,
                scopes=scopes,
            )
        except IntegrityError:
            winner = await self.get_by_thumbprint(key_thumbprint)
            if winner is None:
                raise
            if winner.revoked_at is not None:
                return await self.reactivate(winner.id) or winner
            return winner

    async def get(self, client_id: UUID) -> NativeClient | None:
        async with self._sessions() as session:
            return await session.get(NativeClient, client_id)

    async def get_by_thumbprint(self, key_thumbprint: str) -> NativeClient | None:
        async with self._sessions() as session:
            client: NativeClient | None = await session.scalar(
                select(NativeClient).where(NativeClient.key_thumbprint == key_thumbprint)
            )
            return client

    async def get_active_by_thumbprint(self, key_thumbprint: str) -> NativeClient | None:
        async with self._sessions() as session:
            client: NativeClient | None = await session.scalar(
                select(NativeClient).where(
                    NativeClient.key_thumbprint == key_thumbprint,
                    NativeClient.revoked_at.is_(None),
                )
            )
            return client

    async def list_all(self) -> list[NativeClient]:
        async with self._sessions() as session:
            rows = await session.scalars(select(NativeClient).order_by(NativeClient.created_at))
            return list(rows)

    async def list_authorized(self) -> list[NativeClient]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(NativeClient)
                .where(
                    NativeClient.revoked_at.is_(None),
                    exists(
                        select(OAuthAuthorization.id).where(
                            OAuthAuthorization.client_id == NativeClient.id,
                            OAuthAuthorization.approved_at.is_not(None),
                        )
                    ),
                )
                .order_by(NativeClient.created_at)
            )
            return list(rows)

    async def touch(
        self,
        client_id: UUID,
        *,
        now: datetime | None = None,
    ) -> bool:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(NativeClient)
                .where(NativeClient.id == client_id, NativeClient.revoked_at.is_(None))
                .values(last_used_at=observed_at, updated_at=observed_at)
                .returning(NativeClient.id)
            )
            touched = result.scalar_one_or_none() is not None
            await session.commit()
            return touched

    async def update_scopes(self, client_id: UUID, scopes: tuple[str, ...]) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                update(NativeClient)
                .where(NativeClient.id == client_id, NativeClient.revoked_at.is_(None))
                .values(scopes=_encode_scopes(scopes), updated_at=datetime.now(UTC))
                .returning(NativeClient.id)
            )
            updated = result.scalar_one_or_none() is not None
            await session.commit()
            return updated

    async def rename(self, client_id: UUID, display_name: str) -> NativeClient | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(NativeClient)
                .where(NativeClient.id == client_id, NativeClient.revoked_at.is_(None))
                .values(display_name=display_name, updated_at=datetime.now(UTC))
                .returning(NativeClient)
            )
            client = result.scalar_one_or_none()
            await session.commit()
            return client

    async def revoke(self, client_id: UUID) -> bool:
        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(NativeClient)
                .where(NativeClient.id == client_id, NativeClient.revoked_at.is_(None))
                .values(revoked_at=observed_at, updated_at=observed_at)
                .returning(NativeClient.id)
            )
            revoked = result.scalar_one_or_none() is not None
            if revoked:
                await session.execute(
                    update(AuthToken)
                    .where(AuthToken.client_id == client_id, AuthToken.revoked_at.is_(None))
                    .values(revoked_at=observed_at)
                )
            await session.commit()
            return revoked

    async def reactivate(self, client_id: UUID) -> NativeClient | None:
        """Clear revocation so the same device key can start a new flow.

        Old tokens stay revoked; the next successful authorization issues
        fresh ones.
        """

        observed_at = datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(NativeClient)
                .where(NativeClient.id == client_id, NativeClient.revoked_at.is_not(None))
                .values(revoked_at=None, updated_at=observed_at)
                .returning(NativeClient)
            )
            client = result.scalar_one_or_none()
            await session.commit()
            return client


class AuthTokenRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def issue(
        self,
        raw_token: str,
        *,
        kind: str,
        scopes: tuple[str, ...],
        key_thumbprint: str | None,
        expires_at: datetime,
        epoch: int,
        client_id: UUID | None = None,
        family_id: UUID | None = None,
        parent_token_id: UUID | None = None,
        authenticated_at: datetime | None = None,
    ) -> AuthToken:
        if kind not in {"access", "refresh", "cli"}:
            raise ValueError("unsupported authentication token kind")
        async with self._sessions() as session:
            token = await _insert_auth_token(
                session,
                raw_token=raw_token,
                kind=kind,
                encoded_scopes=_encode_scopes(scopes),
                key_thumbprint=key_thumbprint,
                expires_at=expires_at,
                epoch=epoch,
                client_id=client_id,
                family_id=family_id,
                parent_token_id=parent_token_id,
                authenticated_at=authenticated_at,
            )
            if token is None:
                state = await session.get(AuthenticationState, 1)
                epoch_changed = state is None or state.epoch != epoch
                await session.rollback()
                if epoch_changed:
                    raise AuthenticationStateChanged("authentication epoch changed")
                raise NativeClientRevoked("native client is missing, revoked, or key-mismatched")
            await session.commit()
            return token

    async def get_active(
        self,
        raw_token: str,
        *,
        epoch: int,
        kind: str | None = None,
        now: datetime | None = None,
    ) -> AuthToken | None:
        observed_at = now or datetime.now(UTC)
        conditions = [
            AuthToken.token_digest == digest_secret(raw_token),
            AuthToken.epoch == epoch,
            AuthToken.expires_at > observed_at,
            AuthToken.revoked_at.is_(None),
            AuthToken.rotated_at.is_(None),
            exists(
                select(AuthenticationState.id).where(
                    AuthenticationState.id == 1,
                    AuthenticationState.epoch == epoch,
                )
            ),
        ]
        if kind is not None:
            conditions.append(AuthToken.kind == kind)
        conditions.append(
            or_(
                AuthToken.client_id.is_(None),
                exists(
                    select(NativeClient.id).where(
                        NativeClient.id == AuthToken.client_id,
                        NativeClient.key_thumbprint == AuthToken.key_thumbprint,
                        NativeClient.revoked_at.is_(None),
                    )
                ),
            )
        )
        async with self._sessions() as session:
            token: AuthToken | None = await session.scalar(select(AuthToken).where(*conditions))
            if token is not None and token.authenticated_at is not None:
                token.authenticated_at = as_utc(token.authenticated_at)
            return token

    async def rotate_refresh(
        self,
        raw_refresh: str,
        replacement: str,
        *,
        expires_at: datetime,
        epoch: int,
        now: datetime | None = None,
    ) -> AuthToken | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.token_digest == digest_secret(raw_refresh),
                    AuthToken.kind == "refresh",
                    AuthToken.epoch == epoch,
                    AuthToken.expires_at > observed_at,
                    AuthToken.rotated_at.is_(None),
                    AuthToken.revoked_at.is_(None),
                )
                .values(rotated_at=observed_at)
                .returning(
                    AuthToken.id,
                    AuthToken.client_id,
                    AuthToken.scopes,
                    AuthToken.key_thumbprint,
                    AuthToken.family_id,
                    AuthToken.authenticated_at,
                )
            )
            row = result.one_or_none()
            if row is None:
                replay_family = await session.scalar(
                    select(AuthToken.family_id).where(
                        AuthToken.token_digest == digest_secret(raw_refresh),
                        AuthToken.kind == "refresh",
                        AuthToken.epoch == epoch,
                        AuthToken.rotated_at.is_not(None),
                    )
                )
                if replay_family is not None:
                    await session.execute(
                        update(AuthToken)
                        .where(
                            AuthToken.family_id == replay_family,
                            AuthToken.revoked_at.is_(None),
                        )
                        .values(revoked_at=observed_at)
                    )
                await session.commit()
                return None
            token = await _insert_auth_token(
                session,
                raw_token=replacement,
                kind="refresh",
                client_id=row[1],
                encoded_scopes=row[2],
                key_thumbprint=row[3],
                family_id=row[4],
                parent_token_id=row[0],
                epoch=epoch,
                expires_at=expires_at,
                authenticated_at=row[5],
                now=observed_at,
            )
            if token is None:
                state = await session.get(AuthenticationState, 1)
                epoch_changed = state is None or state.epoch != epoch
                await session.rollback()
                if epoch_changed:
                    raise AuthenticationStateChanged("authentication epoch changed")
                raise NativeClientRevoked("native client was revoked during refresh rotation")
            await session.commit()
            return token

    async def rotate_refresh_pair(
        self,
        raw_refresh: str,
        replacement_refresh: str,
        raw_access: str,
        *,
        access_expires_at: datetime,
        refresh_expires_at: datetime,
        epoch: int,
        key_thumbprint: str,
        now: datetime | None = None,
    ) -> RotatedTokenPair | None:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.token_digest == digest_secret(raw_refresh),
                    AuthToken.kind == "refresh",
                    AuthToken.epoch == epoch,
                    AuthToken.key_thumbprint == key_thumbprint,
                    AuthToken.expires_at > observed_at,
                    AuthToken.rotated_at.is_(None),
                    AuthToken.revoked_at.is_(None),
                )
                .values(rotated_at=observed_at)
                .returning(
                    AuthToken.id,
                    AuthToken.client_id,
                    AuthToken.scopes,
                    AuthToken.key_thumbprint,
                    AuthToken.family_id,
                    AuthToken.authenticated_at,
                )
            )
            row = result.one_or_none()
            if row is None:
                replay_family = await session.scalar(
                    select(AuthToken.family_id).where(
                        AuthToken.token_digest == digest_secret(raw_refresh),
                        AuthToken.kind == "refresh",
                        AuthToken.epoch == epoch,
                        AuthToken.key_thumbprint == key_thumbprint,
                        AuthToken.rotated_at.is_not(None),
                    )
                )
                if replay_family is not None:
                    await session.execute(
                        update(AuthToken)
                        .where(
                            AuthToken.family_id == replay_family,
                            AuthToken.revoked_at.is_(None),
                        )
                        .values(revoked_at=observed_at)
                    )
                await session.commit()
                return None
            access = await _insert_auth_token(
                session,
                raw_token=raw_access,
                kind="access",
                client_id=row[1],
                encoded_scopes=row[2],
                key_thumbprint=row[3],
                family_id=row[4],
                epoch=epoch,
                expires_at=access_expires_at,
                authenticated_at=row[5],
                now=observed_at,
            )
            refresh = await _insert_auth_token(
                session,
                raw_token=replacement_refresh,
                kind="refresh",
                client_id=row[1],
                encoded_scopes=row[2],
                key_thumbprint=row[3],
                family_id=row[4],
                parent_token_id=row[0],
                epoch=epoch,
                expires_at=refresh_expires_at,
                authenticated_at=row[5],
                now=observed_at,
            )
            if access is None or refresh is None:
                await session.rollback()
                return None
            await session.commit()
            return RotatedTokenPair(access_token=access, refresh_token=refresh)

    async def revoke(self, raw_token: str) -> bool:
        async with self._sessions() as session:
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.token_digest == digest_secret(raw_token),
                    AuthToken.revoked_at.is_(None),
                )
                .values(revoked_at=datetime.now(UTC))
                .returning(AuthToken.id)
            )
            revoked = result.scalar_one_or_none() is not None
            await session.commit()
            return revoked

    async def revoke_owned_family(
        self,
        raw_token: str,
        *,
        client_id: UUID,
        key_thumbprint: str,
        now: datetime | None = None,
    ) -> bool:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            token = await session.scalar(
                select(AuthToken).where(
                    AuthToken.token_digest == digest_secret(raw_token),
                    AuthToken.client_id == client_id,
                    AuthToken.key_thumbprint == key_thumbprint,
                )
            )
            if token is None:
                return False
            family_condition = (
                AuthToken.family_id == token.family_id
                if token.family_id is not None
                else AuthToken.id == token.id
            )
            result = await session.execute(
                update(AuthToken)
                .where(
                    AuthToken.client_id == client_id,
                    AuthToken.key_thumbprint == key_thumbprint,
                    family_condition,
                    AuthToken.revoked_at.is_(None),
                )
                .values(revoked_at=observed_at)
                .returning(AuthToken.id)
            )
            revoked = bool(result.scalars().all())
            await session.commit()
            return revoked
