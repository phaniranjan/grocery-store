from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import String, delete, func, not_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import HydratedCartRow
from app.modules.catalogue.models import CategoryModel, ProductModel
from app.modules.checkout.models import IdempotencyKeyModel
from app.modules.customers.models import CustomerAddressModel, CustomerProfileModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.orders.models import (
    CollectionFulfilmentModel,
    CollectionFulfilmentStatus,
    DeliveryFulfilmentModel,
    OrderItemModel,
    OrderModel,
    OrderStatusHistoryModel,
    StockReservationModel,
)
from app.modules.payments.models import PaymentModel
from app.modules.pricing_vat.models import StoreSettingsModel, TaxCategoryModel
from app.modules.promotions.calculator import normalize_promo_code
from app.modules.promotions.models import PromotionModel, PromotionRedemptionModel
from app.modules.slots.models import FulfilmentSlotModel


class CheckoutRepository(Protocol):
    """Persistence contract enforcing global lock ordering across checkout transactions."""

    async def flush(self) -> None: ...

    async def try_insert_idempotency_in_progress(self, entry: IdempotencyKeyModel) -> bool: ...

    async def get_idempotency_for_update(
        self,
        *,
        user_id: UUID,
        endpoint: str,
        key: str,
    ) -> IdempotencyKeyModel | None: ...

    async def get_idempotency_by_order_id_in_progress(
        self,
        order_id: UUID,
        *,
        endpoint: str,
        for_update: bool = False,
    ) -> IdempotencyKeyModel | None: ...

    async def cleanup_expired_idempotency_keys(self, now: datetime) -> int: ...

    async def get_customer_profile_by_user_id(
        self, user_id: UUID
    ) -> CustomerProfileModel | None: ...

    async def get_customer_address(
        self, customer_id: UUID, address_id: UUID
    ) -> CustomerAddressModel | None: ...

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None: ...

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]: ...

    async def clear_cart_items(self, cart_id: UUID) -> int: ...

    async def get_store_settings(self) -> StoreSettingsModel | None: ...

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None: ...

    async def get_promotion_by_code(
        self,
        code: str,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None: ...

    async def get_promotion_by_id(
        self,
        promotion_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None: ...

    async def count_customer_redemptions(self, promotion_id: UUID, customer_id: UUID) -> int: ...

    async def get_promotion_redemption_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionRedemptionModel | None: ...

    async def delete_promotion_redemption(self, redemption: PromotionRedemptionModel) -> None: ...

    async def add_promotion_redemption(
        self, redemption: PromotionRedemptionModel
    ) -> PromotionRedemptionModel: ...

    async def add_order(self, order: OrderModel) -> OrderModel: ...

    async def get_order_by_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> OrderModel | None: ...

    async def get_slot_by_id(
        self, slot_id: UUID, *, for_update: bool = False
    ) -> FulfilmentSlotModel | None: ...

    async def lock_inventory_items_ordered(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, InventoryItemModel]: ...

    async def add_stock_reservations(
        self, reservations: Sequence[StockReservationModel]
    ) -> None: ...

    async def get_stock_reservations_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[StockReservationModel]: ...

    async def list_active_reservation_product_ids(self, order_id: UUID) -> list[UUID]: ...

    async def add_order_items(self, items: Sequence[OrderItemModel]) -> None: ...

    async def list_order_items(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[OrderItemModel]: ...

    async def add_order_status_history(self, entry: OrderStatusHistoryModel) -> None: ...

    async def add_delivery_fulfilment(self, entry: DeliveryFulfilmentModel) -> None: ...

    async def add_collection_fulfilment(self, entry: CollectionFulfilmentModel) -> None: ...

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID
    ) -> DeliveryFulfilmentModel | None: ...

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID
    ) -> CollectionFulfilmentModel | None: ...

    async def is_active_pickup_code(self, pickup_code: str) -> bool: ...

    async def get_payment_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None: ...

    async def add_payment(self, payment: PaymentModel) -> PaymentModel: ...

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel: ...


class SqlAlchemyCheckoutRepository:
    """Async SQLAlchemy repository for two-phase checkout with deterministic lock ordering."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def flush(self) -> None:
        await self._session.flush()

    async def try_insert_idempotency_in_progress(self, entry: IdempotencyKeyModel) -> bool:
        stmt = (
            pg_insert(IdempotencyKeyModel)
            .values(
                id=entry.id,
                key=entry.key,
                user_id=entry.user_id,
                endpoint=entry.endpoint,
                request_hash=entry.request_hash,
                status=entry.status,
                response_status=entry.response_status,
                response_body=entry.response_body,
                expires_at=entry.expires_at,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "endpoint", "key"])
            .returning(IdempotencyKeyModel.id)
        )
        inserted_id = (await self._session.scalars(stmt)).first()
        return inserted_id is not None

    async def get_idempotency_for_update(
        self,
        *,
        user_id: UUID,
        endpoint: str,
        key: str,
    ) -> IdempotencyKeyModel | None:
        stmt = (
            select(IdempotencyKeyModel)
            .where(
                IdempotencyKeyModel.user_id == user_id,
                IdempotencyKeyModel.endpoint == endpoint,
                IdempotencyKeyModel.key == key,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(stmt)).first()

    async def get_idempotency_by_order_id_in_progress(
        self,
        order_id: UUID,
        *,
        endpoint: str,
        for_update: bool = False,
    ) -> IdempotencyKeyModel | None:
        stmt = select(IdempotencyKeyModel).where(
            IdempotencyKeyModel.endpoint == endpoint,
            IdempotencyKeyModel.status == "IN_PROGRESS",
            IdempotencyKeyModel.response_body["order_id"].astext == str(order_id),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def cleanup_expired_idempotency_keys(self, now: datetime) -> int:
        pending_order_exists = (
            select(OrderModel.id)
            .where(
                OrderModel.status == "PENDING_PAYMENT",
                func.cast(OrderModel.id, String)
                == IdempotencyKeyModel.response_body["order_id"].astext,
            )
            .exists()
        )
        stmt = delete(IdempotencyKeyModel).where(
            IdempotencyKeyModel.expires_at <= now,
            not_(pending_order_exists),
        )
        result = await self._session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def get_customer_address(
        self, customer_id: UUID, address_id: UUID
    ) -> CustomerAddressModel | None:
        stmt = select(CustomerAddressModel).where(
            CustomerAddressModel.id == address_id,
            CustomerAddressModel.customer_id == customer_id,
        )
        return (await self._session.scalars(stmt)).first()

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None:
        stmt = select(CartModel).where(CartModel.customer_id == customer_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]:
        stmt = (
            select(
                CartItemModel,
                ProductModel,
                CategoryModel,
                TaxCategoryModel,
                InventoryItemModel,
            )
            .join(ProductModel, CartItemModel.product_id == ProductModel.id)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(CartItemModel.cart_id == cart_id)
            .order_by(CartItemModel.product_id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return [
            (row[0], row[1], row[2], row[3], row[4])
            for row in (await self._session.execute(stmt)).all()
        ]

    async def clear_cart_items(self, cart_id: UUID) -> int:
        stmt = delete(CartItemModel).where(CartItemModel.cart_id == cart_id)
        result = await self._session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    async def get_store_settings(self) -> StoreSettingsModel | None:
        stmt = select(StoreSettingsModel).where(StoreSettingsModel.id == 1)
        return (await self._session.scalars(stmt)).first()

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None:
        stmt = select(TaxCategoryModel).where(TaxCategoryModel.code == code)
        if active_only:
            stmt = stmt.where(TaxCategoryModel.is_active.is_(True))
        return (await self._session.scalars(stmt)).first()

    async def get_promotion_by_code(
        self,
        code: str,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        normalized = normalize_promo_code(code)
        stmt = select(PromotionModel).where(func.upper(PromotionModel.code) == normalized)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_promotion_by_id(
        self,
        promotion_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        stmt = select(PromotionModel).where(PromotionModel.id == promotion_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def count_customer_redemptions(self, promotion_id: UUID, customer_id: UUID) -> int:
        stmt = select(func.count(PromotionRedemptionModel.id)).where(
            PromotionRedemptionModel.promotion_id == promotion_id,
            PromotionRedemptionModel.customer_id == customer_id,
        )
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def get_promotion_redemption_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionRedemptionModel | None:
        stmt = select(PromotionRedemptionModel).where(PromotionRedemptionModel.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def delete_promotion_redemption(self, redemption: PromotionRedemptionModel) -> None:
        await self._session.delete(redemption)

    async def add_promotion_redemption(
        self, redemption: PromotionRedemptionModel
    ) -> PromotionRedemptionModel:
        self._session.add(redemption)
        return redemption

    async def add_order(self, order: OrderModel) -> OrderModel:
        self._session.add(order)
        return order

    async def get_order_by_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> OrderModel | None:
        stmt = select(OrderModel).where(OrderModel.id == order_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_slot_by_id(
        self, slot_id: UUID, *, for_update: bool = False
    ) -> FulfilmentSlotModel | None:
        stmt = select(FulfilmentSlotModel).where(FulfilmentSlotModel.id == slot_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def lock_inventory_items_ordered(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, InventoryItemModel]:
        sorted_ids = sorted(set(product_ids))
        if not sorted_ids:
            return {}
        stmt = (
            select(InventoryItemModel)
            .where(InventoryItemModel.product_id.in_(sorted_ids))
            .order_by(InventoryItemModel.product_id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        rows = list((await self._session.scalars(stmt)).all())
        return {row.product_id: row for row in rows}

    async def add_stock_reservations(self, reservations: Sequence[StockReservationModel]) -> None:
        for res in sorted(reservations, key=lambda r: r.product_id):
            self._session.add(res)

    async def get_stock_reservations_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[StockReservationModel]:
        stmt = (
            select(StockReservationModel)
            .where(StockReservationModel.order_id == order_id)
            .order_by(StockReservationModel.product_id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def list_active_reservation_product_ids(self, order_id: UUID) -> list[UUID]:
        stmt = (
            select(StockReservationModel.product_id)
            .where(
                StockReservationModel.order_id == order_id,
                StockReservationModel.status == "ACTIVE",
            )
            .order_by(StockReservationModel.product_id.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def add_order_items(self, items: Sequence[OrderItemModel]) -> None:
        for item in items:
            self._session.add(item)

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

    async def add_order_status_history(self, entry: OrderStatusHistoryModel) -> None:
        self._session.add(entry)

    async def add_delivery_fulfilment(self, entry: DeliveryFulfilmentModel) -> None:
        self._session.add(entry)

    async def add_collection_fulfilment(self, entry: CollectionFulfilmentModel) -> None:
        self._session.add(entry)

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID
    ) -> DeliveryFulfilmentModel | None:
        stmt = select(DeliveryFulfilmentModel).where(DeliveryFulfilmentModel.order_id == order_id)
        return (await self._session.scalars(stmt)).first()

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID
    ) -> CollectionFulfilmentModel | None:
        stmt = select(CollectionFulfilmentModel).where(
            CollectionFulfilmentModel.order_id == order_id
        )
        return (await self._session.scalars(stmt)).first()

    async def is_active_pickup_code(self, pickup_code: str) -> bool:
        stmt = select(CollectionFulfilmentModel.id).where(
            CollectionFulfilmentModel.pickup_code == pickup_code,
            CollectionFulfilmentModel.status != CollectionFulfilmentStatus.COLLECTED.value,
        )
        return (await self._session.scalar(stmt)) is not None

    async def get_payment_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None:
        stmt = select(PaymentModel).where(PaymentModel.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def add_payment(self, payment: PaymentModel) -> PaymentModel:
        self._session.add(payment)
        return payment

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._session.add(entry)
        return entry
