from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import DeliveryFulfilmentModel, OrderModel, OrderStatus
from app.modules.orders.repository import OrdersRepository, SqlAlchemyOrdersRepository
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType


class DeliveryRepository(OrdersRepository, Protocol):
    """Persistence contract for home delivery route manifests and dispatch updates."""

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> DeliveryFulfilmentModel | None: ...

    async def list_delivery_manifest(
        self,
        *,
        slot_id: UUID | None = None,
        delivery_status: str | None = None,
        order_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[OrderModel, DeliveryFulfilmentModel, FulfilmentSlotModel]], int]: ...


class SqlAlchemyDeliveryRepository(SqlAlchemyOrdersRepository):
    """Async SQLAlchemy repository for home delivery manifests and fulfilment transitions."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> DeliveryFulfilmentModel | None:
        stmt = select(DeliveryFulfilmentModel).where(DeliveryFulfilmentModel.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_delivery_manifest(
        self,
        *,
        slot_id: UUID | None = None,
        delivery_status: str | None = None,
        order_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[OrderModel, DeliveryFulfilmentModel, FulfilmentSlotModel]], int]:
        filters = [OrderModel.fulfilment_type == FulfilmentType.DELIVERY.value]
        if order_status is not None:
            filters.append(OrderModel.status == order_status)
        else:
            filters.append(
                OrderModel.status.notin_(
                    [OrderStatus.PENDING_PAYMENT.value, OrderStatus.CANCELLED.value]
                )
            )
        if slot_id is not None:
            filters.append(OrderModel.slot_id == slot_id)
        if delivery_status is not None:
            filters.append(DeliveryFulfilmentModel.status == delivery_status)

        count_stmt = (
            select(func.count(OrderModel.id))
            .join(DeliveryFulfilmentModel, DeliveryFulfilmentModel.order_id == OrderModel.id)
            .join(FulfilmentSlotModel, FulfilmentSlotModel.id == OrderModel.slot_id)
            .where(*filters)
        )
        total = int((await self._session.scalar(count_stmt)) or 0)

        rows_stmt = (
            select(OrderModel, DeliveryFulfilmentModel, FulfilmentSlotModel)
            .join(DeliveryFulfilmentModel, DeliveryFulfilmentModel.order_id == OrderModel.id)
            .join(FulfilmentSlotModel, FulfilmentSlotModel.id == OrderModel.slot_id)
            .where(*filters)
            .order_by(
                FulfilmentSlotModel.starts_at.asc(),
                DeliveryFulfilmentModel.eircode.asc(),
                OrderModel.created_at.asc(),
                OrderModel.id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(rows_stmt)).all()
        return [(row[0], row[1], row[2]) for row in rows], total
