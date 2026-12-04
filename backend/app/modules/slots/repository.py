from collections.abc import Sequence
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import and_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel
from app.modules.pricing_vat.models import StoreSettingsModel
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType


class SlotRepository(Protocol):
    """Persistence contract for fulfilment slots and store delivery configuration."""

    async def list_open_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        now: datetime,
    ) -> list[FulfilmentSlotModel]: ...

    async def list_all_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[FulfilmentSlotModel]: ...

    async def get_slot_by_id(
        self,
        slot_id: UUID,
        *,
        for_update: bool = False,
    ) -> FulfilmentSlotModel | None: ...

    async def get_slot_by_type_and_starts(
        self,
        slot_type: FulfilmentType,
        starts_at: datetime,
    ) -> FulfilmentSlotModel | None: ...

    async def get_existing_type_starts(
        self,
        keys: Sequence[tuple[str, datetime]],
    ) -> set[tuple[str, datetime]]: ...

    async def add_slot(self, slot: FulfilmentSlotModel) -> FulfilmentSlotModel: ...

    async def add_slots_skip_conflicts(
        self,
        slots: Sequence[FulfilmentSlotModel],
    ) -> list[FulfilmentSlotModel]: ...

    async def get_store_settings(self) -> StoreSettingsModel | None: ...

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel: ...


class SqlAlchemySlotRepository:
    """Async SQLAlchemy repository for fulfilment slots (never owns commits)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_open_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        now: datetime,
    ) -> list[FulfilmentSlotModel]:
        stmt = (
            select(FulfilmentSlotModel)
            .where(
                FulfilmentSlotModel.is_blocked.is_(False),
                FulfilmentSlotModel.cutoff_at > now,
                FulfilmentSlotModel.reserved_count < FulfilmentSlotModel.max_orders,
            )
            .order_by(FulfilmentSlotModel.starts_at.asc(), FulfilmentSlotModel.slot_type.asc())
        )
        if slot_type is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_type == slot_type.value)
        if from_date is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_date <= to_date)
        return list((await self._session.scalars(stmt)).all())

    async def list_all_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[FulfilmentSlotModel]:
        stmt = select(FulfilmentSlotModel).order_by(
            FulfilmentSlotModel.starts_at.asc(),
            FulfilmentSlotModel.slot_type.asc(),
        )
        if slot_type is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_type == slot_type.value)
        if from_date is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_date >= from_date)
        if to_date is not None:
            stmt = stmt.where(FulfilmentSlotModel.slot_date <= to_date)
        return list((await self._session.scalars(stmt)).all())

    async def get_slot_by_id(
        self,
        slot_id: UUID,
        *,
        for_update: bool = False,
    ) -> FulfilmentSlotModel | None:
        stmt = select(FulfilmentSlotModel).where(FulfilmentSlotModel.id == slot_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_slot_by_type_and_starts(
        self,
        slot_type: FulfilmentType,
        starts_at: datetime,
    ) -> FulfilmentSlotModel | None:
        stmt = select(FulfilmentSlotModel).where(
            FulfilmentSlotModel.slot_type == slot_type.value,
            FulfilmentSlotModel.starts_at == starts_at,
        )
        return (await self._session.scalars(stmt)).first()

    async def get_existing_type_starts(
        self,
        keys: Sequence[tuple[str, datetime]],
    ) -> set[tuple[str, datetime]]:
        if not keys:
            return set()
        stmt = select(FulfilmentSlotModel.slot_type, FulfilmentSlotModel.starts_at).where(
            tuple_(FulfilmentSlotModel.slot_type, FulfilmentSlotModel.starts_at).in_(list(keys))
        )
        rows = (await self._session.execute(stmt)).all()
        return {(row[0], row[1]) for row in rows}

    async def add_slot(self, slot: FulfilmentSlotModel) -> FulfilmentSlotModel:
        self._session.add(slot)
        return slot

    async def add_slots_skip_conflicts(
        self,
        slots: Sequence[FulfilmentSlotModel],
    ) -> list[FulfilmentSlotModel]:
        if not slots:
            return []
        values = [
            {
                "id": slot.id,
                "slot_type": slot.slot_type,
                "slot_date": slot.slot_date,
                "starts_at": slot.starts_at,
                "ends_at": slot.ends_at,
                "cutoff_at": slot.cutoff_at,
                "max_orders": slot.max_orders,
                "reserved_count": slot.reserved_count,
                "is_blocked": slot.is_blocked,
            }
            for slot in slots
        ]
        stmt = (
            pg_insert(FulfilmentSlotModel)
            .values(values)
            .on_conflict_do_nothing(index_elements=["slot_type", "starts_at"])
            .returning(FulfilmentSlotModel.id)
        )
        inserted_ids = set((await self._session.scalars(stmt)).all())
        return [slot for slot in slots if slot.id in inserted_ids]

    async def get_store_settings(self) -> StoreSettingsModel | None:
        stmt = select(StoreSettingsModel).where(and_(StoreSettingsModel.id == 1))
        return (await self._session.scalars(stmt)).first()

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._session.add(entry)
        return entry
