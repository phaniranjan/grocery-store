from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import ProductModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.inventory.models import InventoryItemModel, InventoryMovementModel
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    CollectionFulfilmentModel,
    DeliveryAttemptModel,
    DeliveryFulfilmentModel,
    OrderItemModel,
    OrderModel,
    OrderStatusHistoryModel,
    StockReservationModel,
    SubstitutionRecordModel,
)
from app.modules.payments.models import PaymentModel, RefundModel
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from app.modules.promotions.models import PromotionModel, PromotionRedemptionModel
from app.modules.slots.models import FulfilmentSlotModel


class OrdersRepository(Protocol):
    """Persistence contract for customer/admin order queries, picking, and refunds."""

    async def flush(self) -> None: ...

    async def get_customer_profile_by_user_id(
        self, user_id: UUID
    ) -> CustomerProfileModel | None: ...

    async def list_orders(
        self,
        *,
        customer_id: UUID | None = None,
        status: str | None = None,
        slot_id: UUID | None = None,
        fulfilment_type: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[OrderModel], int]: ...

    async def get_order_by_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> OrderModel | None: ...

    async def get_order_item_by_id(
        self,
        order_id: UUID,
        item_id: UUID,
        *,
        for_update: bool = False,
    ) -> OrderItemModel | None: ...

    async def list_order_items(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[OrderItemModel]: ...

    async def count_order_items_by_order_ids(
        self, order_ids: Sequence[UUID]
    ) -> dict[UUID, int]: ...

    async def get_slot_by_id(
        self, slot_id: UUID, *, for_update: bool = False
    ) -> FulfilmentSlotModel | None: ...

    async def list_slots_by_ids(
        self, slot_ids: Sequence[UUID]
    ) -> dict[UUID, FulfilmentSlotModel]: ...

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID
    ) -> DeliveryFulfilmentModel | None: ...

    async def list_delivery_attempts_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[DeliveryAttemptModel]: ...

    async def add_delivery_attempt(self, attempt: DeliveryAttemptModel) -> DeliveryAttemptModel: ...

    async def count_delivery_attempts_by_order_ids(
        self, order_ids: Sequence[UUID]
    ) -> dict[UUID, int]: ...

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID
    ) -> CollectionFulfilmentModel | None: ...

    async def list_order_status_history(self, order_id: UUID) -> list[OrderStatusHistoryModel]: ...

    async def list_substitutions_for_order(
        self, order_id: UUID
    ) -> list[SubstitutionRecordModel]: ...

    async def get_substitution_by_order_item_id(
        self, order_item_id: UUID
    ) -> SubstitutionRecordModel | None: ...

    async def add_substitution_record(
        self, record: SubstitutionRecordModel
    ) -> SubstitutionRecordModel: ...

    async def get_product_by_id(self, product_id: UUID) -> ProductModel | None: ...

    async def lock_inventory_items_ordered(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, InventoryItemModel]: ...

    async def get_stock_reservations_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[StockReservationModel]: ...

    async def add_stock_reservations(
        self, reservations: Sequence[StockReservationModel]
    ) -> None: ...

    async def add_inventory_movements(self, movements: list[InventoryMovementModel]) -> None: ...

    async def get_promotion_by_id(
        self, promotion_id: UUID, *, for_update: bool = False
    ) -> PromotionModel | None: ...

    async def get_promotion_redemption_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PromotionRedemptionModel | None: ...

    async def delete_promotion_redemption(self, redemption: PromotionRedemptionModel) -> None: ...

    async def get_payment_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None: ...

    async def list_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]: ...

    async def add_refund(self, refund: RefundModel) -> RefundModel: ...

    async def release_pending_refund_lease(
        self,
        *,
        refund_id: UUID,
        lease_owner: str,
    ) -> bool: ...

    async def add_order_status_history(self, entry: OrderStatusHistoryModel) -> None: ...

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel: ...

    async def enqueue_outbox_job_idempotent(self, job: OutboxJobModel) -> bool: ...


class SqlAlchemyOrdersRepository(SqlAlchemyPaymentWebhookRepository):
    """Async SQLAlchemy repository for orders, picking, substitutions, and refunds."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def list_orders(
        self,
        *,
        customer_id: UUID | None = None,
        status: str | None = None,
        slot_id: UUID | None = None,
        fulfilment_type: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[OrderModel], int]:
        filters = []
        if customer_id is not None:
            filters.append(OrderModel.customer_id == customer_id)
        if status is not None:
            filters.append(OrderModel.status == status)
        if slot_id is not None:
            filters.append(OrderModel.slot_id == slot_id)
        if fulfilment_type is not None:
            filters.append(OrderModel.fulfilment_type == fulfilment_type)
        cleaned_q = q.strip() if q else ""
        if cleaned_q:
            escaped_q = cleaned_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            filters.append(OrderModel.order_number.ilike(f"%{escaped_q}%", escape="\\"))

        count_stmt = select(func.count(OrderModel.id)).where(*filters)
        total = int((await self._session.scalar(count_stmt)) or 0)

        items_stmt = (
            select(OrderModel)
            .where(*filters)
            .order_by(OrderModel.created_at.desc(), OrderModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        orders = list((await self._session.scalars(items_stmt)).all())
        return orders, total

    async def get_order_item_by_id(
        self,
        order_id: UUID,
        item_id: UUID,
        *,
        for_update: bool = False,
    ) -> OrderItemModel | None:
        stmt = select(OrderItemModel).where(
            OrderItemModel.order_id == order_id,
            OrderItemModel.id == item_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_order_items(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[OrderItemModel]:
        stmt = (
            select(OrderItemModel)
            .where(OrderItemModel.order_id == order_id)
            .order_by(OrderItemModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def count_order_items_by_order_ids(self, order_ids: Sequence[UUID]) -> dict[UUID, int]:
        unique_ids = list(dict.fromkeys(order_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(OrderItemModel.order_id, func.count(OrderItemModel.id))
            .where(OrderItemModel.order_id.in_(unique_ids))
            .group_by(OrderItemModel.order_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {order_id: int(count) for order_id, count in rows}

    async def list_slots_by_ids(self, slot_ids: Sequence[UUID]) -> dict[UUID, FulfilmentSlotModel]:
        unique_ids = list(dict.fromkeys(slot_ids))
        if not unique_ids:
            return {}
        stmt = select(FulfilmentSlotModel).where(FulfilmentSlotModel.id.in_(unique_ids))
        slots = (await self._session.scalars(stmt)).all()
        return {slot.id: slot for slot in slots}

    async def list_order_status_history(self, order_id: UUID) -> list[OrderStatusHistoryModel]:
        stmt = (
            select(OrderStatusHistoryModel)
            .where(OrderStatusHistoryModel.order_id == order_id)
            .order_by(
                OrderStatusHistoryModel.created_at.asc(),
                OrderStatusHistoryModel.id.asc(),
            )
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_substitutions_for_order(self, order_id: UUID) -> list[SubstitutionRecordModel]:
        stmt = (
            select(SubstitutionRecordModel)
            .join(OrderItemModel, OrderItemModel.id == SubstitutionRecordModel.order_item_id)
            .where(OrderItemModel.order_id == order_id)
            .order_by(SubstitutionRecordModel.created_at.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_substitution_by_order_item_id(
        self, order_item_id: UUID
    ) -> SubstitutionRecordModel | None:
        stmt = select(SubstitutionRecordModel).where(
            SubstitutionRecordModel.order_item_id == order_item_id
        )
        return (await self._session.scalars(stmt)).first()

    async def add_substitution_record(
        self, record: SubstitutionRecordModel
    ) -> SubstitutionRecordModel:
        self._session.add(record)
        return record

    async def get_product_by_id(self, product_id: UUID) -> ProductModel | None:
        stmt = select(ProductModel).where(ProductModel.id == product_id)
        return (await self._session.scalars(stmt)).first()

    async def list_delivery_attempts_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[DeliveryAttemptModel]:
        stmt = (
            select(DeliveryAttemptModel)
            .where(DeliveryAttemptModel.order_id == order_id)
            .order_by(DeliveryAttemptModel.attempt_number.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def add_delivery_attempt(self, attempt: DeliveryAttemptModel) -> DeliveryAttemptModel:
        self._session.add(attempt)
        return attempt

    async def count_delivery_attempts_by_order_ids(
        self, order_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        unique_ids = list(dict.fromkeys(order_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(DeliveryAttemptModel.order_id, func.count(DeliveryAttemptModel.id))
            .where(DeliveryAttemptModel.order_id.in_(unique_ids))
            .group_by(DeliveryAttemptModel.order_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {order_id: int(count) for order_id, count in rows}

    async def list_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]:
        stmt = (
            select(RefundModel)
            .where(RefundModel.order_id == order_id)
            .order_by(RefundModel.created_at.asc(), RefundModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())
