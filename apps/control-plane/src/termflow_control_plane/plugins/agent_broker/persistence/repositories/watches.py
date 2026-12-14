"""Watch and watch-delivery repositories."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.plugins.agent_broker.persistence.models import (
    Watch,
    WatchDelivery,
)


class WatchRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create(
        self,
        *,
        binding_id: UUID,
        conversation_id: UUID,
        pane_id: str,
        condition_kind: str,
        start_cursor: str,
        intent_summary: str,
        watch_generation: int = 0,
        rearm_cursor: str | None = None,
        expiry_at: datetime | None = None,
        one_shot: bool = False,
        state: str = "active",
    ) -> Watch:
        async with self._sessions() as session:
            watch = Watch(
                binding_id=binding_id,
                conversation_id=conversation_id,
                pane_id=pane_id,
                condition_kind=condition_kind,
                start_cursor=start_cursor,
                watch_generation=watch_generation,
                rearm_cursor=rearm_cursor,
                intent_summary=intent_summary,
                expiry_at=expiry_at,
                one_shot=one_shot,
                state=state,
            )
            session.add(watch)
            await session.commit()
            return watch

    async def get_by_id(self, watch_id: UUID) -> Watch | None:
        async with self._sessions() as session:
            return await session.get(Watch, watch_id)

    async def list_for_binding(self, binding_id: UUID) -> list[Watch]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(Watch).where(Watch.binding_id == binding_id).order_by(Watch.created_at)
            )
            return list(rows)

    async def list_active(self, *, now: datetime | None = None) -> list[Watch]:
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(Watch)
                .where(
                    Watch.state == "active",
                    or_(
                        Watch.expiry_at.is_(None),
                        Watch.expiry_at > observed_at,
                    ),
                )
                .order_by(Watch.created_at)
            )
            return list(rows)

    async def advance_generation(
        self,
        watch_id: UUID,
        *,
        rearm_cursor: str | None = None,
    ) -> Watch | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(Watch)
                .where(Watch.id == watch_id)
                .values(
                    watch_generation=Watch.watch_generation + 1,
                    rearm_cursor=rearm_cursor,
                )
                .returning(Watch)
            )
            watch = result.scalar_one_or_none()
            await session.commit()
            return watch

    async def cancel(self, watch_id: UUID) -> Watch | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(Watch)
                .where(Watch.id == watch_id, Watch.state == "active")
                .values(state="cancelled")
                .returning(Watch)
            )
            watch = result.scalar_one_or_none()
            await session.commit()
            return watch

    async def set_expiry(self, watch_id: UUID, expiry_at: datetime) -> Watch | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(Watch)
                .where(Watch.id == watch_id)
                .values(expiry_at=expiry_at)
                .returning(Watch)
            )
            watch = result.scalar_one_or_none()
            await session.commit()
            return watch

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete watches whose deadline has passed (plan §15 purge sweep).

        Delivery receipts cascade away with their watch.
        """
        observed_at = now or datetime.now(UTC)
        async with self._sessions() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(Watch).where(
                        Watch.expiry_at.is_not(None),
                        Watch.expiry_at <= observed_at,
                    )
                ),
            )
            count = int(result.rowcount or 0)
            await session.commit()
            return count


class WatchDeliveryRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def create_unique(
        self,
        *,
        watch_id: UUID,
        delivery_key: str,
        trigger_event_id: UUID | None = None,
        inbox_item_id: UUID | None = None,
    ) -> WatchDelivery:
        """Create a delivery receipt exactly once per delivery key; a duplicate
        key returns the already-persisted receipt."""
        try:
            async with self._sessions() as session:
                delivery = WatchDelivery(
                    watch_id=watch_id,
                    delivery_key=delivery_key,
                    trigger_event_id=trigger_event_id,
                    inbox_item_id=inbox_item_id,
                )
                session.add(delivery)
                await session.commit()
                return delivery
        except IntegrityError:
            existing = await self.get_by_key(delivery_key)
            if existing is None:
                # A uniqueness race normally means another transaction won
                # and its row is immediately readable.  Treat a missing row
                # as an invariant violation instead of returning ``None``
                # through a repository method whose contract is non-optional.
                raise RuntimeError(
                    "watch delivery uniqueness conflict but the existing row was not found"
                ) from None
            return existing

    async def get_by_key(self, delivery_key: str) -> WatchDelivery | None:
        async with self._sessions() as session:
            delivery: WatchDelivery | None = await session.scalar(
                select(WatchDelivery).where(WatchDelivery.delivery_key == delivery_key)
            )
            return delivery

    async def record_attempt(
        self,
        delivery_id: UUID,
        *,
        last_error: str | None = None,
        next_attempt_at: datetime | None = None,
    ) -> WatchDelivery | None:
        async with self._sessions() as session:
            result = await session.execute(
                update(WatchDelivery)
                .where(WatchDelivery.id == delivery_id)
                .values(
                    attempt_count=WatchDelivery.attempt_count + 1,
                    last_error=last_error,
                    next_attempt_at=next_attempt_at,
                )
                .returning(WatchDelivery)
            )
            delivery = result.scalar_one_or_none()
            await session.commit()
            return delivery
