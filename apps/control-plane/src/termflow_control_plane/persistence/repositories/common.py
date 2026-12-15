"""Shared helpers, exceptions, and result types for core repositories."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import exists, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from termflow_control_plane.auth.context import as_utc
from termflow_control_plane.persistence.models import (
    AuthenticationState,
    AuthToken,
    NativeClient,
    OAuthAuthorization,
)


def digest_secret(value: str | bytes) -> str:
    encoded = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(encoded).hexdigest()


def _encode_scopes(scopes: tuple[str, ...]) -> str:
    return json.dumps(sorted(set(scopes)), separators=(",", ":"))


def decode_scopes(encoded: str) -> tuple[str, ...]:
    value = json.loads(encoded)
    if not isinstance(value, list) or not all(isinstance(scope, str) for scope in value):
        raise ValueError("persisted authentication scopes are malformed")
    return tuple(value)


async def _insert_auth_token(
    session: AsyncSession,
    *,
    raw_token: str,
    kind: str,
    encoded_scopes: str,
    key_thumbprint: str | None,
    expires_at: datetime,
    epoch: int,
    client_id: UUID | None = None,
    family_id: UUID | None = None,
    parent_token_id: UUID | None = None,
    authenticated_at: datetime | None = None,
    now: datetime | None = None,
) -> AuthToken | None:
    observed_at = as_utc(now or datetime.now(UTC))
    persisted_authenticated_at = as_utc(authenticated_at) if authenticated_at is not None else None
    token_id = uuid4()
    effective_family_id = family_id or (uuid4() if kind == "refresh" else None)
    conditions = [
        exists(
            select(AuthenticationState.id).where(
                AuthenticationState.id == 1,
                AuthenticationState.epoch == epoch,
            )
        )
    ]
    if client_id is not None:
        conditions.append(
            exists(
                select(NativeClient.id).where(
                    NativeClient.id == client_id,
                    NativeClient.key_thumbprint == key_thumbprint,
                    NativeClient.revoked_at.is_(None),
                )
            )
        )
    source = select(
        literal(token_id),
        literal(digest_secret(raw_token)),
        literal(kind),
        literal(client_id),
        literal(encoded_scopes),
        literal(key_thumbprint),
        literal(effective_family_id),
        literal(parent_token_id),
        literal(epoch),
        literal(expires_at),
        literal(persisted_authenticated_at),
        literal(observed_at),
    ).where(*conditions)
    result = await session.execute(
        insert(AuthToken)
        .from_select(
            [
                AuthToken.id,
                AuthToken.token_digest,
                AuthToken.kind,
                AuthToken.client_id,
                AuthToken.scopes,
                AuthToken.key_thumbprint,
                AuthToken.family_id,
                AuthToken.parent_token_id,
                AuthToken.epoch,
                AuthToken.expires_at,
                AuthToken.authenticated_at,
                AuthToken.created_at,
            ],
            source,
        )
        .returning(AuthToken)
    )
    token = result.scalar_one_or_none()
    if token is not None:
        # SQLite's DateTime type returns naive values even when timezone=True.
        # Normalize the detached ORM view at this boundary so callers cannot
        # accidentally compare a persisted UTC instant as local time.
        if token.authenticated_at is not None:
            token.authenticated_at = as_utc(token.authenticated_at)
        await session.execute(
            update(NativeClient)
            .where(NativeClient.id == client_id, NativeClient.revoked_at.is_(None))
            .values(last_used_at=observed_at, updated_at=observed_at)
        )
    return token


class InstanceOwnershipError(RuntimeError):
    pass


class InstallationRevoked(RuntimeError):
    pass


class NativeClientRevoked(RuntimeError):
    pass


class AuthenticationStateChanged(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ConsumedEnrollment:
    id: UUID
    display_name: str | None


@dataclass(frozen=True, slots=True)
class ExchangedAuthorization:
    authorization: OAuthAuthorization
    access_token: AuthToken
    refresh_token: AuthToken


@dataclass(frozen=True, slots=True)
class RotatedTokenPair:
    access_token: AuthToken
    refresh_token: AuthToken


@dataclass(frozen=True, slots=True)
class CreatedDeviceAuthorization:
    """Raw device-flow values returned once to the requesting native client."""

    id: UUID
    device_code: str = field(repr=False)
    user_code: str = field(repr=False)
    expires_at: datetime
    interval: int
    status: str = "pending"

    @property
    def authorization_id(self) -> UUID:
        return self.id


@dataclass(frozen=True, slots=True)
class DeviceAuthorizationRequest:
    """Persistence-facing input for creating a device authorization transaction."""

    client_id: UUID
    scopes: tuple[str, ...]
    pkce_challenge: str
    expires_at: datetime
    epoch: int = 1
    interval: int = 5
    redirect_uri: str = ""
    request_state: str = ""
    transaction_secret: str | None = None
