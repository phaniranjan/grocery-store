from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.customers.models import CustomerProfileModel
from app.modules.orders.models import CollectionFulfilmentModel, OrderModel, OrderStatus
from app.modules.orders.repository import OrdersRepository, SqlAlchemyOrdersRepository
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType


class CollectionRepository(OrdersRepository, Protocol):
    """Persistence contract for Click & Collect staging queues and pickup handovers."""

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> CollectionFulfilmentModel | None: ...

    async def list_collection_queue(
        self,
        *,
        slot_id: UUID | None = None,
        collection_status: str | None = None,
        order_status: str | None = None,
        pickup_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[
        list[
            tuple[
                OrderModel,
                CollectionFulfilmentModel,
                FulfilmentSlotModel,
                CustomerProfileModel | None,
            ]
        ],
        int,
    ]: ...


class SqlAlchemyCollectionRepository(SqlAlchemyOrdersRepository):
    """Async SQLAlchemy repository for Click & Collect staging and handover operations."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> CollectionFulfilmentModel | None:
        stmt = select(CollectionFulfilmentModel).where(
            CollectionFulfilmentModel.order_id == order_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_collection_queue(
        self,
        *,
        slot_id: UUID | None = None,
        collection_status: str | None = None,
        order_status: str | None = None,
        pickup_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[
        list[
            tuple[
                OrderModel,
                CollectionFulfilmentModel,
                FulfilmentSlotModel,
                CustomerProfileModel | None,
            ]
        ],
        int,
    ]:
        filters = [OrderModel.fulfilment_type == FulfilmentType.COLLECTION.value]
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
        if collection_status is not None:
            filters.append(CollectionFulfilmentModel.status == collection_status)
        if pickup_code is not None and pickup_code.strip():
            filters.append(
                func.upper(CollectionFulfilmentModel.pickup_code) == pickup_code.strip().upper()
            )

        count_stmt = (
            select(func.count(OrderModel.id))
            .join(CollectionFulfilmentModel, CollectionFulfilmentModel.order_id == OrderModel.id)
            .join(FulfilmentSlotModel, FulfilmentSlotModel.id == OrderModel.slot_id)
            .where(*filters)
        )
        total = int((await self._session.scalar(count_stmt)) or 0)

        rows_stmt = (
            select(
                OrderModel,
                CollectionFulfilmentModel,
                FulfilmentSlotModel,
                CustomerProfileModel,
            )
            .join(CollectionFulfilmentModel, CollectionFulfilmentModel.order_id == OrderModel.id)
            .join(FulfilmentSlotModel, FulfilmentSlotModel.id == OrderModel.slot_id)
            .outerjoin(CustomerProfileModel, CustomerProfileModel.id == OrderModel.customer_id)
            .where(*filters)
            .order_by(
                FulfilmentSlotModel.starts_at.asc(),
                OrderModel.created_at.asc(),
                OrderModel.id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(rows_stmt)).all()
        return [(row[0], row[1], row[2], row[3]) for row in rows], total
