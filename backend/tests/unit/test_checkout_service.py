from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import cast
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    InsufficientStockError,
    PaymentRejectedError,
    TaxConfigurationUnconfirmedError,
    ValidationDomainError,
)
from app.modules.audit.models import AuditLogModel
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import HydratedCartRow
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.checkout.gateway import PaymentInitiationResult
from app.modules.checkout.models import IdempotencyKeyModel, IdempotencyStatus
from app.modules.checkout.schemas import CheckoutConfirmRequest, CheckoutPreviewRequest
from app.modules.checkout.service import CHECKOUT_CONFIRM_ENDPOINT, CheckoutService
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.inventory.models import InventoryItemModel, InventoryMovementModel
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    CollectionFulfilmentModel,
    DeliveryFulfilmentModel,
    OrderItemModel,
    OrderModel,
    OrderStatus,
    OrderStatusHistoryModel,
    StockReservationModel,
    StockReservationStatus,
)
from app.modules.payments.models import (
    LocalSimulatedPaymentIntentModel,
    PaymentModel,
    PaymentStatus,
    RefundModel,
    WebhookEventModel,
)
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.promotions.models import DiscountType, PromotionModel, PromotionRedemptionModel
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from sqlalchemy.ext.asyncio import AsyncSession


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.lock_trace: list[str] = []
        self.idempotency: dict[tuple[UUID, str, str], IdempotencyKeyModel] = {}
        self.profiles: dict[UUID, CustomerProfileModel] = {}
        self.addresses: dict[UUID, CustomerAddressModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.carts: dict[UUID, CartModel] = {}
        self.cart_items: dict[tuple[UUID, UUID], CartItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.slots: dict[UUID, FulfilmentSlotModel] = {}
        self.promos: dict[str, PromotionModel] = {}
        self.redemptions: list[PromotionRedemptionModel] = []
        self.orders: dict[UUID, OrderModel] = {}
        self.order_items: list[OrderItemModel] = []
        self.stock_reservations: list[StockReservationModel] = []
        self.status_history: list[OrderStatusHistoryModel] = []
        self.delivery_fulfilments: dict[UUID, DeliveryFulfilmentModel] = {}
        self.collection_fulfilments: dict[UUID, CollectionFulfilmentModel] = {}
        self.payments: dict[UUID, PaymentModel] = {}
        self.refunds: list[RefundModel] = []
        self.webhook_events: dict[str, WebhookEventModel] = {}
        self.inventory_movements: list[InventoryMovementModel] = []
        self.outbox_jobs: list[OutboxJobModel] = []
        self.audit_logs: list[AuditLogModel] = []
        self.simulated_payment_intents: dict[str, LocalSimulatedPaymentIntentModel] = {}


class _SnapshotUoW:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state
        self.session: AsyncSession = cast(AsyncSession, object())
        self._committed = False
        self._snapshot = deepcopy(state)

    async def __aenter__(self) -> "_SnapshotUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if not self._committed:
            await self.rollback()

    async def commit(self) -> None:
        self._committed = True

    async def rollback(self) -> None:
        self._state.idempotency = self._snapshot.idempotency
        self._state.inventory = self._snapshot.inventory
        self._state.carts = self._snapshot.carts
        self._state.cart_items = self._snapshot.cart_items
        self._state.slots = self._snapshot.slots
        self._state.promos = self._snapshot.promos
        self._state.redemptions = self._snapshot.redemptions
        self._state.orders = self._snapshot.orders
        self._state.order_items = self._snapshot.order_items
        self._state.stock_reservations = self._snapshot.stock_reservations
        self._state.status_history = self._snapshot.status_history
        self._state.delivery_fulfilments = self._snapshot.delivery_fulfilments
        self._state.collection_fulfilments = self._snapshot.collection_fulfilments
        self._state.payments = self._snapshot.payments
        self._state.refunds = self._snapshot.refunds
        self._state.webhook_events = self._snapshot.webhook_events
        self._state.inventory_movements = self._snapshot.inventory_movements
        self._state.outbox_jobs = self._snapshot.outbox_jobs
        self._state.audit_logs = self._snapshot.audit_logs
        self._state.simulated_payment_intents = self._snapshot.simulated_payment_intents


class _MemoryCheckoutRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def flush(self) -> None:
        self._state.lock_trace.append("flush_order")

    async def sync_refund_request_on_refund_succeeded(
        self,
        *,
        refund_id: UUID,
        now: datetime,
    ) -> UUID | None:
        _ = (refund_id, now)
        return None

    async def try_insert_idempotency_in_progress(self, entry: IdempotencyKeyModel) -> bool:
        k = (entry.user_id, entry.endpoint, entry.key)
        if k in self._state.idempotency:
            return False
        self._state.idempotency[k] = entry
        return True

    async def get_idempotency_for_update(
        self, *, user_id: UUID, endpoint: str, key: str
    ) -> IdempotencyKeyModel | None:
        return self._state.idempotency.get((user_id, endpoint, key))

    async def get_idempotency_by_order_id_in_progress(
        self,
        order_id: UUID,
        *,
        endpoint: str,
        for_update: bool = False,
    ) -> IdempotencyKeyModel | None:
        _ = for_update
        for entry in self._state.idempotency.values():
            if (
                entry.endpoint == endpoint
                and entry.status == IdempotencyStatus.IN_PROGRESS.value
                and isinstance(entry.response_body, dict)
                and entry.response_body.get("order_id") == str(order_id)
            ):
                return entry
        return None

    async def cleanup_expired_idempotency_keys(self, now: datetime) -> int:
        to_delete: list[tuple[UUID, str, str]] = []
        for k, entry in self._state.idempotency.items():
            if entry.expires_at > now:
                continue
            oid_str = (
                entry.response_body.get("order_id")
                if isinstance(entry.response_body, dict)
                else None
            )
            linked_pending = False
            if isinstance(oid_str, str):
                try:
                    order = self._state.orders.get(UUID(oid_str))
                    linked_pending = (
                        order is not None and order.status == OrderStatus.PENDING_PAYMENT.value
                    )
                except ValueError:
                    linked_pending = False
            if not linked_pending:
                to_delete.append(k)
        for k in to_delete:
            del self._state.idempotency[k]
        return len(to_delete)

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles.get(user_id)

    async def get_customer_address(
        self, customer_id: UUID, address_id: UUID
    ) -> CustomerAddressModel | None:
        addr = self._state.addresses.get(address_id)
        if addr is None or addr.customer_id != customer_id:
            return None
        return addr

    async def get_cart_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CartModel | None:
        if for_update:
            self._state.lock_trace.append("lock_cart")
        return self._state.carts.get(customer_id)

    async def list_cart_items_hydrated(
        self, cart_id: UUID, *, for_update: bool = False
    ) -> list[HydratedCartRow]:
        _ = for_update
        rows: list[HydratedCartRow] = []
        for item in self._state.cart_items.values():
            if item.cart_id != cart_id:
                continue
            product = self._state.products[item.product_id]
            rows.append(
                (
                    item,
                    product,
                    self._state.categories[product.category_id],
                    self._state.tax_categories[product.tax_category_id],
                    self._state.inventory[product.id],
                )
            )
        return sorted(rows, key=lambda r: r[0].product_id)

    async def clear_cart_items(self, cart_id: UUID) -> int:
        keys = [k for k, v in self._state.cart_items.items() if v.cart_id == cart_id]
        for k in keys:
            self._state.cart_items.pop(k, None)
        return len(keys)

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def get_tax_category_by_code(
        self, code: str, *, active_only: bool = True
    ) -> TaxCategoryModel | None:
        return next(
            (
                t
                for t in self._state.tax_categories.values()
                if t.code == code and (not active_only or t.is_active)
            ),
            None,
        )

    async def get_promotion_by_code(
        self, code: str, *, for_update: bool = False
    ) -> PromotionModel | None:
        if for_update:
            self._state.lock_trace.append("lock_promo")
        return self._state.promos.get(code.strip().upper())

    async def get_promotion_by_id(
        self, promotion_id: UUID, *, for_update: bool = False
    ) -> PromotionModel | None:
        if for_update:
            self._state.lock_trace.append("lock_promo")
        return next((p for p in self._state.promos.values() if p.id == promotion_id), None)

    async def count_customer_redemptions(self, promotion_id: UUID, customer_id: UUID) -> int:
        return sum(
            1
            for r in self._state.redemptions
            if r.promotion_id == promotion_id and r.customer_id == customer_id
        )

    async def get_promotion_redemption_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PromotionRedemptionModel | None:
        _ = for_update
        return next((r for r in self._state.redemptions if r.order_id == order_id), None)

    async def delete_promotion_redemption(self, redemption: PromotionRedemptionModel) -> None:
        self._state.redemptions = [r for r in self._state.redemptions if r.id != redemption.id]

    async def add_promotion_redemption(
        self, redemption: PromotionRedemptionModel
    ) -> PromotionRedemptionModel:
        self._state.redemptions.append(redemption)
        return redemption

    async def add_order(self, order: OrderModel) -> OrderModel:
        self._state.lock_trace.append("insert_order")
        self._state.orders[order.id] = order
        return order

    async def get_order_by_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> OrderModel | None:
        if for_update:
            self._state.lock_trace.append("lock_order")
        return self._state.orders.get(order_id)

    async def get_slot_by_id(
        self, slot_id: UUID, *, for_update: bool = False
    ) -> FulfilmentSlotModel | None:
        if for_update:
            self._state.lock_trace.append("lock_slot")
        return self._state.slots.get(slot_id)

    async def lock_inventory_items_ordered(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, InventoryItemModel]:
        sorted_ids = sorted(set(product_ids))
        for pid in sorted_ids:
            self._state.lock_trace.append(f"lock_inventory:{pid}")
        return {
            pid: self._state.inventory[pid] for pid in sorted_ids if pid in self._state.inventory
        }

    async def add_stock_reservations(self, reservations: Sequence[StockReservationModel]) -> None:
        for res in sorted(reservations, key=lambda r: r.product_id):
            self._state.lock_trace.append(f"insert_reservation:{res.product_id}")
            self._state.stock_reservations.append(res)

    async def get_stock_reservations_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[StockReservationModel]:
        rows = sorted(
            [r for r in self._state.stock_reservations if r.order_id == order_id],
            key=lambda r: r.product_id,
        )
        if for_update:
            for r in rows:
                self._state.lock_trace.append(f"lock_reservation:{r.product_id}")
        return rows

    async def list_active_reservation_product_ids(self, order_id: UUID) -> list[UUID]:
        return sorted(
            r.product_id
            for r in self._state.stock_reservations
            if r.order_id == order_id and r.status == StockReservationStatus.ACTIVE.value
        )

    async def add_order_items(self, items: Sequence[OrderItemModel]) -> None:
        self._state.order_items.extend(items)

    async def list_order_items(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[OrderItemModel]:
        _ = for_update
        items = [i for i in self._state.order_items if i.order_id == order_id]
        items.sort(key=lambda i: i.id)
        return items

    async def add_order_status_history(self, entry: OrderStatusHistoryModel) -> None:
        self._state.status_history.append(entry)

    async def add_delivery_fulfilment(self, entry: DeliveryFulfilmentModel) -> None:
        self._state.delivery_fulfilments[entry.order_id] = entry

    async def add_collection_fulfilment(self, entry: CollectionFulfilmentModel) -> None:
        self._state.collection_fulfilments[entry.order_id] = entry

    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID
    ) -> DeliveryFulfilmentModel | None:
        return self._state.delivery_fulfilments.get(order_id)

    async def get_collection_fulfilment_by_order(
        self, order_id: UUID
    ) -> CollectionFulfilmentModel | None:
        return self._state.collection_fulfilments.get(order_id)

    async def is_active_pickup_code(self, pickup_code: str) -> bool:
        return any(
            c.pickup_code == pickup_code and c.status != "COLLECTED"
            for c in self._state.collection_fulfilments.values()
        )

    async def get_payment_by_order_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None:
        _ = for_update
        return self._state.payments.get(order_id)

    async def add_payment(self, payment: PaymentModel) -> PaymentModel:
        self._state.payments[payment.order_id] = payment
        return payment

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry

    async def try_insert_webhook_event(self, event: WebhookEventModel) -> bool:
        if event.stripe_event_id in self._state.webhook_events:
            return False
        self._state.webhook_events[event.stripe_event_id] = event
        return True

    async def get_webhook_event_for_update(self, stripe_event_id: str) -> WebhookEventModel | None:
        self._state.lock_trace.append("lock_webhook")
        return self._state.webhook_events.get(stripe_event_id)

    async def get_payment_by_stripe_intent_id(
        self, payment_intent_id: str, *, for_update: bool = False
    ) -> PaymentModel | None:
        _ = for_update
        return next(
            (
                p
                for p in self._state.payments.values()
                if p.stripe_payment_intent_id == payment_intent_id
            ),
            None,
        )

    async def list_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]:
        _ = for_update
        return [r for r in self._state.refunds if r.order_id == order_id]

    async def add_refund(self, refund: RefundModel) -> RefundModel:
        self._state.refunds.append(refund)
        return refund

    async def add_inventory_movements(self, movements: list[InventoryMovementModel]) -> None:
        self._state.inventory_movements.extend(movements)

    async def enqueue_outbox_job_idempotent(self, job: OutboxJobModel) -> bool:
        if job.dedupe_key is not None and any(
            j.dedupe_key == job.dedupe_key for j in self._state.outbox_jobs
        ):
            return False
        self._state.outbox_jobs.append(job)
        return True

    async def list_stale_pending_order_candidates(
        self,
        *,
        stale_created_before: datetime,
        now: datetime,
        limit: int,
    ) -> list[tuple[UUID, str, Decimal, str | None, datetime | None]]:
        results: list[tuple[datetime, tuple[UUID, str, Decimal, str | None, datetime | None]]] = []
        for order in self._state.orders.values():
            if order.status != OrderStatus.PENDING_PAYMENT.value:
                continue
            active_res = [
                r
                for r in self._state.stock_reservations
                if r.order_id == order.id and r.status == StockReservationStatus.ACTIVE.value
            ]
            min_exp = min((r.expires_at for r in active_res), default=None)
            is_stale = order.created_at <= stale_created_before or (
                min_exp is not None and min_exp <= now
            )
            if not is_stale:
                continue
            pmt = self._state.payments.get(order.id)
            pi_id = pmt.stripe_payment_intent_id if pmt is not None else None
            results.append(
                (
                    order.created_at,
                    (order.id, order.order_number, order.total_amount, pi_id, min_exp),
                )
            )
        results.sort(key=lambda pair: pair[0])
        return [item for _, item in results[:limit]]

    async def list_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str]]:
        candidates: list[tuple[datetime, tuple[UUID, UUID, str, Decimal, str]]] = []
        for refund in self._state.refunds:
            if refund.status != "PENDING" or refund.created_at > stale_before:
                continue
            if refund.locked_by is not None and refund.locked_by.startswith("quarantine:"):
                continue
            payment = self._state.payments.get(refund.order_id)
            if payment is None:
                continue
            candidates.append(
                (
                    refund.created_at,
                    (
                        refund.id,
                        refund.order_id,
                        payment.stripe_payment_intent_id,
                        refund.amount,
                        refund.reason,
                    ),
                )
            )
        candidates.sort(key=lambda pair: pair[0])
        return [item for _, item in candidates[:limit]]

    async def claim_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        now: datetime,
        lease_owner: str,
        lease_expires_at: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str, str | None]]:
        candidates: list[tuple[datetime, RefundModel, str]] = []
        for refund in self._state.refunds:
            if refund.status != "PENDING" or refund.created_at > stale_before:
                continue
            if refund.locked_by is not None and refund.locked_by.startswith("quarantine:"):
                continue
            if refund.lease_expires_at is not None and refund.lease_expires_at > now:
                continue
            payment = self._state.payments.get(refund.order_id)
            if payment is None:
                continue
            candidates.append((refund.created_at, refund, payment.stripe_payment_intent_id))
        candidates.sort(key=lambda pair: (pair[0], pair[1].id))
        claimed: list[tuple[UUID, UUID, str, Decimal, str, str | None]] = []
        for _, refund, pi_id in candidates[:limit]:
            refund.locked_by = lease_owner
            refund.lease_expires_at = lease_expires_at
            claimed.append(
                (
                    refund.id,
                    refund.order_id,
                    pi_id,
                    refund.amount,
                    refund.reason,
                    refund.stripe_refund_id,
                )
            )
        return claimed

    async def release_pending_refund_lease(
        self,
        *,
        refund_id: UUID,
        lease_owner: str,
    ) -> bool:
        for refund in self._state.refunds:
            if (
                refund.id == refund_id
                and refund.status == "PENDING"
                and refund.locked_by == lease_owner
            ):
                refund.locked_by = None
                refund.lease_expires_at = None
                return True
        return False

    async def try_insert_simulated_payment_intent(
        self,
        intent: LocalSimulatedPaymentIntentModel,
    ) -> bool:
        if any(
            row.order_id == intent.order_id or row.payment_intent_id == intent.payment_intent_id
            for row in self._state.simulated_payment_intents.values()
        ):
            return False
        self._state.simulated_payment_intents[intent.payment_intent_id] = intent
        return True

    async def get_simulated_payment_intent(
        self,
        payment_intent_id: str,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None:
        _ = for_update
        return self._state.simulated_payment_intents.get(payment_intent_id)

    async def get_simulated_payment_intent_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None:
        _ = for_update
        return next(
            (
                row
                for row in self._state.simulated_payment_intents.values()
                if row.order_id == order_id
            ),
            None,
        )


class _ControllableGateway:
    def __init__(self, *, fail_uncertain: bool = False) -> None:
        self.fail_uncertain = fail_uncertain
        self.calls: list[tuple[UUID, str, int]] = []

    async def initiate_payment(
        self,
        *,
        order_id: UUID,
        order_number: str,
        amount_eur: Decimal,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
    ) -> PaymentInitiationResult:
        _ = (order_number, amount_eur, currency)
        self.calls.append((order_id, idempotency_key, amount_cents))
        if self.fail_uncertain:
            raise ExternalServiceUnavailableError(
                "Upstream payment gateway timed out.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        return PaymentInitiationResult(
            payment_intent_id=f"pi_test_{order_id}",
            client_secret=f"pi_test_{order_id}_secret",
            payment_status=PaymentStatus.REQUIRES_PAYMENT,
        )


def _seed_checkout_world(
    state: _MemoryState,
) -> tuple[UUID, UUID, UUID, UUID, UUID, UUID]:
    user_id = uuid4()
    customer_id = uuid4()
    state.profiles[user_id] = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Aoife",
        last_name="Ryan",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
    )
    address_id = uuid4()
    state.addresses[address_id] = CustomerAddressModel(
        id=address_id,
        customer_id=customer_id,
        label="Home",
        line_1="14 Grafton Street",
        line_2=None,
        city="Dublin",
        county="Dublin",
        eircode="D02 X285",
        delivery_notes="Ring bell",
        is_default=True,
    )
    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id, name="Pantry", slug="pantry", sort_order=1, is_active=True
    )
    std_tax_id = uuid4()
    zero_tax_id = uuid4()
    state.tax_categories[std_tax_id] = TaxCategoryModel(
        id=std_tax_id,
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.tax_categories[zero_tax_id] = TaxCategoryModel(
        id=zero_tax_id, code="ZERO_0", name="Zero 0%", rate=Decimal("0.0000"), is_active=True
    )
    state.store_settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Grocer",
        min_order_eur=Decimal("15.00"),
        delivery_fee_eur=Decimal("5.99"),
        free_delivery_threshold_eur=Decimal("100.00"),
        collection_fee_eur=Decimal("0.00"),
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
        allowed_eircode_prefixes=["D01", "D02"],
    )

    # Create two products with deterministic UUID ordering so we can verify lock order ASC
    id_a = UUID("00000000-0000-4000-8000-000000000001")
    id_b = UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
    state.products[id_a] = ProductModel(
        id=id_a,
        category_id=cat_id,
        tax_category_id=std_tax_id,
        sku="COLA-12",
        name="Craft Cola",
        slug="craft-cola",
        unit_price_incl_vat=Decimal("10.00"),
        deposit_amount_eur=Decimal("1.50"),
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="6-pack",
        is_active=True,
    )
    state.inventory[id_a] = InventoryItemModel(
        product_id=id_a,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("2.000"),
    )
    state.products[id_b] = ProductModel(
        id=id_b,
        category_id=cat_id,
        tax_category_id=zero_tax_id,
        sku="BREAD-1",
        name="Sourdough",
        slug="sourdough",
        unit_price_incl_vat=Decimal("10.00"),
        deposit_amount_eur=Decimal("0.00"),
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="Loaf",
        is_active=True,
    )
    state.inventory[id_b] = InventoryItemModel(
        product_id=id_b,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("2.000"),
    )

    cart_id = uuid4()
    state.carts[customer_id] = CartModel(
        id=cart_id, customer_id=customer_id, promo_code="SAVE2", updated_at=state.now
    )
    # Intentionally add id_b before id_a in cart_items to confirm lock sorting ASC
    state.cart_items[(cart_id, id_b)] = CartItemModel(
        id=uuid4(),
        cart_id=cart_id,
        product_id=id_b,
        quantity=Decimal("1.000"),
        substitution_pref=SubstitutionPreference.REFUND.value,
    )
    state.cart_items[(cart_id, id_a)] = CartItemModel(
        id=uuid4(),
        cart_id=cart_id,
        product_id=id_a,
        quantity=Decimal("1.000"),
        substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
    )

    deliv_slot_id = uuid4()
    coll_slot_id = uuid4()
    state.slots[deliv_slot_id] = FulfilmentSlotModel(
        id=deliv_slot_id,
        slot_type=FulfilmentType.DELIVERY.value,
        slot_date=date(2026, 12, 5),
        starts_at=state.now + timedelta(hours=6),
        ends_at=state.now + timedelta(hours=8),
        cutoff_at=state.now + timedelta(hours=4),
        max_orders=3,
        reserved_count=0,
        is_blocked=False,
    )
    state.slots[coll_slot_id] = FulfilmentSlotModel(
        id=coll_slot_id,
        slot_type=FulfilmentType.COLLECTION.value,
        slot_date=date(2026, 12, 5),
        starts_at=state.now + timedelta(hours=6),
        ends_at=state.now + timedelta(hours=8),
        cutoff_at=state.now + timedelta(hours=4),
        max_orders=3,
        reserved_count=0,
        is_blocked=False,
    )

    state.promos["SAVE2"] = PromotionModel(
        id=uuid4(),
        code="SAVE2",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("2.00"),
        min_order_eur=Decimal("15.00"),
        max_total_uses=5,
        max_uses_per_customer=1,
        current_uses=0,
        starts_at=state.now - timedelta(days=1),
        ends_at=state.now + timedelta(days=5),
        is_active=True,
    )
    return user_id, address_id, deliv_slot_id, coll_slot_id, id_a, id_b


@pytest.mark.unit
async def test_checkout_confirm_global_lock_order_idempotency_and_rollback() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, address_id, deliv_slot_id, _coll_slot_id, id_a, id_b = _seed_checkout_world(state)
    gateway = _ControllableGateway()
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    preview = await service.preview_checkout(
        user_id,
        CheckoutPreviewRequest(
            fulfilment_type=FulfilmentType.DELIVERY,
            slot_id=deliv_slot_id,
            address_id=address_id,
        ),
    )
    assert preview.subtotal_incl_vat == Decimal("20.00")
    assert preview.discount_amount == Decimal("2.00")
    assert preview.delivery_fee_incl_vat == Decimal("5.99")
    assert preview.deposit_total == Decimal("1.50")
    assert preview.total_amount == Decimal("25.49")

    # Missing Idempotency-Key fails before touching state
    req = CheckoutConfirmRequest(
        fulfilment_type=FulfilmentType.DELIVERY,
        slot_id=deliv_slot_id,
        address_id=address_id,
    )
    with pytest.raises(ValidationDomainError, match="Idempotency-Key"):
        await service.confirm_checkout(user_id, req, idempotency_key="   ")

    # Confirm checkout and verify global lock order: Order -> Slot -> Inventory ASC -> Res
    confirm = await service.confirm_checkout(user_id, req, idempotency_key="key-1")
    assert confirm.status == OrderStatus.PENDING_PAYMENT
    assert confirm.total_amount == Decimal("25.49")
    assert confirm.promo_code == "SAVE2"
    assert state.slots[deliv_slot_id].reserved_count == 1
    assert state.inventory[id_a].reserved_qty == Decimal("1.000")
    assert state.inventory[id_b].reserved_qty == Decimal("1.000")
    assert state.promos["SAVE2"].current_uses == 1
    assert len(state.redemptions) == 1
    assert len(state.cart_items) == 0

    slot_idx = state.lock_trace.index("lock_slot")
    inv_a_idx = state.lock_trace.index(f"lock_inventory:{id_a}")
    inv_b_idx = state.lock_trace.index(f"lock_inventory:{id_b}")
    promo_idx = state.lock_trace.index("lock_promo")
    order_idx = state.lock_trace.index("insert_order")
    res_a_idx = state.lock_trace.index(f"insert_reservation:{id_a}")
    res_b_idx = state.lock_trace.index(f"insert_reservation:{id_b}")
    assert slot_idx < inv_a_idx < inv_b_idx < promo_idx < order_idx < res_a_idx < res_b_idx

    # Completed replay returns exact cached response without calling gateway twice
    replayed = await service.confirm_checkout(user_id, req, idempotency_key="key-1")
    assert replayed == confirm
    assert len(gateway.calls) == 1

    # Differing payload on completed key raises IdempotencyConflictError
    with pytest.raises(IdempotencyConflictError):
        await service.confirm_checkout(
            user_id,
            CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=deliv_slot_id,
                address_id=address_id,
                customer_notes="different body",
            ),
            idempotency_key="key-1",
        )


@pytest.mark.unit
async def test_checkout_payment_uncertainty_preserves_holds_and_recovers_on_retry() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv_slot_id, coll_slot_id, id_a, id_b = _seed_checkout_world(state)
    gateway = _ControllableGateway(fail_uncertain=True)
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    req = CheckoutConfirmRequest(
        fulfilment_type=FulfilmentType.COLLECTION,
        slot_id=coll_slot_id,
    )
    with pytest.raises(ExternalServiceUnavailableError) as exc_info:
        await service.confirm_checkout(user_id, req, idempotency_key="key-uncertain")
    assert exc_info.value.code == "PAYMENT_STATUS_UNCERTAIN"
    order_id = UUID(exc_info.value.details[0]["order_id"])

    # Tx1 holds remain intact while payment status is uncertain!
    assert state.orders[order_id].status == OrderStatus.PENDING_PAYMENT.value
    assert state.slots[coll_slot_id].reserved_count == 1
    assert state.inventory[id_a].reserved_qty == Decimal("1.000")
    assert state.inventory[id_b].reserved_qty == Decimal("1.000")
    assert all(r.status == StockReservationStatus.ACTIVE.value for r in state.stock_reservations)
    assert state.collection_fulfilments[order_id].pickup_code is not None
    idem = state.idempotency[(user_id, CHECKOUT_CONFIRM_ENDPOINT, "key-uncertain")]
    assert idem.status == IdempotencyStatus.IN_PROGRESS.value
    assert idem.response_status == 503

    # Retrying with the SAME Idempotency-Key once gateway stabilizes completes Phase B -> Tx2
    gateway.fail_uncertain = False
    recovered = await service.confirm_checkout(user_id, req, idempotency_key="key-uncertain")
    assert recovered.order_id == order_id
    assert recovered.payment_intent_id == f"pi_test_{order_id}"
    assert recovered.pickup_code == state.collection_fulfilments[order_id].pickup_code
    assert state.slots[coll_slot_id].reserved_count == 1
    assert state.inventory[id_a].reserved_qty == Decimal("1.000")
    assert len(state.orders) == 1
    assert idem.status == IdempotencyStatus.COMPLETED.value

    # Concurrent IN_PROGRESS (response_status=None) raises 409 IDEMPOTENCY_IN_PROGRESS
    state.idempotency[(user_id, CHECKOUT_CONFIRM_ENDPOINT, "key-inflight")] = IdempotencyKeyModel(
        id=uuid4(),
        key="key-inflight",
        user_id=user_id,
        endpoint=CHECKOUT_CONFIRM_ENDPOINT,
        request_hash=idem.request_hash,
        status=IdempotencyStatus.IN_PROGRESS.value,
        response_status=None,
        expires_at=now + timedelta(hours=1),
    )
    with pytest.raises(IdempotencyInProgressError):
        await service.confirm_checkout(user_id, req, idempotency_key="key-inflight")


@pytest.mark.unit
async def test_checkout_guards_tax_confirmation_and_rolls_back_tx1_on_stock_shortage() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, address_id, deliv_slot_id, _coll_slot_id, _id_a, id_b = _seed_checkout_world(state)
    gateway = _ControllableGateway()
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    assert state.store_settings is not None
    state.store_settings.tax_config_confirmed = False
    with pytest.raises(TaxConfigurationUnconfirmedError):
        await service.preview_checkout(
            user_id,
            CheckoutPreviewRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=deliv_slot_id,
                address_id=address_id,
            ),
        )

    state.store_settings.tax_config_confirmed = True
    state.inventory[id_b].on_hand_qty = Decimal("0.000")
    with pytest.raises(InsufficientStockError):
        await service.confirm_checkout(
            user_id,
            CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=deliv_slot_id,
                address_id=address_id,
            ),
            idempotency_key="key-short",
        )
    # Tx1 rolled back completely: zero slot reservations, zero orders, zero idempotency lock left
    assert state.slots[deliv_slot_id].reserved_count == 0
    assert len(state.orders) == 0
    assert len(state.idempotency) == 0
    assert len(gateway.calls) == 0


@pytest.mark.unit
async def test_phase_b_definitive_rejection_compensates_holds_promo_and_caches_422() -> None:
    class _RejectingGateway(_ControllableGateway):
        async def initiate_payment(
            self,
            *,
            order_id: UUID,
            order_number: str,
            amount_eur: Decimal,
            amount_cents: int,
            currency: str,
            idempotency_key: str,
        ) -> PaymentInitiationResult:
            self.calls.append((order_id, idempotency_key, amount_cents))
            _ = (order_number, amount_eur, currency)
            raise PaymentRejectedError(
                "Your card was declined.",
                details=[{"order_id": str(order_id), "stripe_code": "card_declined"}],
            )

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, address_id, deliv_slot_id, _coll_slot_id, id_a, id_b = _seed_checkout_world(state)
    gateway = _RejectingGateway()
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    state.lock_trace.clear()
    req = CheckoutConfirmRequest(
        fulfilment_type=FulfilmentType.DELIVERY,
        slot_id=deliv_slot_id,
        address_id=address_id,
    )
    with pytest.raises(PaymentRejectedError) as exc_info:
        await service.confirm_checkout(user_id, req, idempotency_key="reject-key-1")
    assert exc_info.value.code == "PAYMENT_REJECTED"

    # Stock, slot capacity, and promo redemption are all compensated exactly once
    assert state.slots[deliv_slot_id].reserved_count == 0
    assert state.inventory[id_a].reserved_qty == Decimal("0.000")
    assert state.inventory[id_b].reserved_qty == Decimal("0.000")
    assert state.promos["SAVE2"].current_uses == 0
    assert len(state.redemptions) == 0

    order = next(iter(state.orders.values()))
    assert order.status == OrderStatus.CANCELLED.value
    assert all(r.status == StockReservationStatus.RELEASED.value for r in state.stock_reservations)
    assert any(log.action == "PAYMENT_PHASE_B_COMPENSATED" for log in state.audit_logs)

    # Verify Tx_Compensate global lock order:
    # Order -> Slot -> Inventory ASC -> Reservations -> Promo
    comp_trace = state.lock_trace[state.lock_trace.index("lock_order") :]
    assert comp_trace.index("lock_order") < comp_trace.index("lock_slot")
    assert comp_trace.index("lock_slot") < comp_trace.index(f"lock_inventory:{id_a}")
    assert comp_trace.index(f"lock_inventory:{id_a}") < comp_trace.index(f"lock_inventory:{id_b}")
    assert comp_trace.index(f"lock_inventory:{id_b}") < comp_trace.index(f"lock_reservation:{id_a}")
    assert comp_trace.index(f"lock_reservation:{id_b}") < comp_trace.index("lock_promo")

    # Deterministic replay with same key returns cached 422 rejection without extra Stripe calls
    with pytest.raises(PaymentRejectedError) as replay_exc:
        await service.confirm_checkout(user_id, req, idempotency_key="reject-key-1")
    assert replay_exc.value.code == "PAYMENT_REJECTED"
    assert len(gateway.calls) == 1


@pytest.mark.unit
async def test_idempotency_expiry_and_safe_cleanup_protect_pending_orders() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv_slot_id, coll_slot_id, id_a, id_b = _seed_checkout_world(state)
    gateway = _ControllableGateway(fail_uncertain=True)
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    # Uncertain Phase B leaves IN_PROGRESS key with 503 + PENDING_PAYMENT order
    req = CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id)
    with pytest.raises(ExternalServiceUnavailableError):
        await service.confirm_checkout(user_id, req, idempotency_key="key-ttl")

    repo = _MemoryCheckoutRepo(state)
    state.now = now + timedelta(hours=25)
    # Must NEVER delete IN_PROGRESS record pointing to PENDING_PAYMENT order even past expires_at
    assert await repo.cleanup_expired_idempotency_keys(state.now) == 0
    assert (user_id, CHECKOUT_CONFIRM_ENDPOINT, "key-ttl") in state.idempotency

    # Retry recovers and marks key COMPLETED with new 24h TTL
    gateway.fail_uncertain = False
    confirmed = await service.confirm_checkout(user_id, req, idempotency_key="key-ttl")
    assert confirmed.payment_status == PaymentStatus.REQUIRES_PAYMENT

    # Mark linked order non-pending & advance past COMPLETED TTL -> cleanup deletes, or reuse resets
    state.orders[confirmed.order_id].status = OrderStatus.CONFIRMED.value
    state.now = now + timedelta(hours=60)
    state.slots[coll_slot_id].cutoff_at = state.now + timedelta(hours=2)
    state.slots[coll_slot_id].starts_at = state.now + timedelta(hours=4)
    state.slots[coll_slot_id].ends_at = state.now + timedelta(hours=6)
    # Re-seed cart to exercise expired key reuse before cleanup
    cart = next(iter(state.carts.values()))
    state.cart_items[(cart.id, id_a)] = CartItemModel(
        id=uuid4(), cart_id=cart.id, product_id=id_a, quantity=Decimal("1.000")
    )
    state.cart_items[(cart.id, id_b)] = CartItemModel(
        id=uuid4(), cart_id=cart.id, product_id=id_b, quantity=Decimal("1.000")
    )
    reused = await service.confirm_checkout(user_id, req, idempotency_key="key-ttl")
    assert reused.order_id != confirmed.order_id

    # Advance past the new COMPLETED key TTL with non-pending order -> cleanup removes 1 row
    state.orders[reused.order_id].status = OrderStatus.CONFIRMED.value
    state.now = state.now + timedelta(hours=25)
    assert await repo.cleanup_expired_idempotency_keys(state.now) == 1
