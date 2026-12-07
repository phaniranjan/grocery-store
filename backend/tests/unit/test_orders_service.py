from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    InsufficientStockError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    ValidationDomainError,
)
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.customers.models import SubstitutionPreference
from app.modules.inventory.models import InventoryMovementReason
from app.modules.orders.models import (
    DeliveryAttemptModel,
    OrderItemModel,
    OrderModel,
    OrderStatus,
    PickStatus,
    StockReservationModel,
    StockReservationStatus,
    SubstitutionRecordModel,
)
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    CustomerOrderCancelRequest,
    OrderItemPickAction,
    OrderItemPickRequest,
    OrderItemSubstituteRequest,
)
from app.modules.orders.service import OrdersService
from app.modules.orders.state_machine import (
    ADMIN_PATCH_ALLOWED_TRANSITIONS,
    validate_order_transition,
)
from app.modules.payments.models import PaymentModel, PaymentStatus, RefundStatus
from app.modules.promotions.models import DiscountType, PromotionModel, PromotionRedemptionModel
from app.modules.slots.models import FulfilmentType

from tests.unit.test_checkout_service import (
    _MemoryCheckoutRepo,
    _MemoryState,
    _seed_checkout_world,
    _SnapshotUoW,
)
from tests.unit.test_payments_service import _MockStripeGateway


class _OrdersMemoryState(_MemoryState):
    def __init__(self, now: datetime) -> None:
        super().__init__(now)
        self.substitutions: list[SubstitutionRecordModel] = []
        self.delivery_attempts: list[DeliveryAttemptModel] = []


class _OrdersSnapshotUoW(_SnapshotUoW):
    def __init__(self, state: _OrdersMemoryState) -> None:
        super().__init__(state)
        self._orders_state = state
        self._substitutions_snapshot = deepcopy(state.substitutions)
        self._attempts_snapshot = deepcopy(state.delivery_attempts)

    async def __aenter__(self) -> "_OrdersSnapshotUoW":
        return self

    async def rollback(self) -> None:
        await super().rollback()
        self._orders_state.substitutions = self._substitutions_snapshot
        self._orders_state.delivery_attempts = self._attempts_snapshot


class _MemoryOrdersRepo(_MemoryCheckoutRepo):
    def __init__(self, state: _OrdersMemoryState) -> None:
        super().__init__(state)
        self._orders_state = state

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
        rows = list(self._orders_state.orders.values())
        if customer_id is not None:
            rows = [o for o in rows if o.customer_id == customer_id]
        if status is not None:
            rows = [o for o in rows if o.status == status]
        if slot_id is not None:
            rows = [o for o in rows if o.slot_id == slot_id]
        if fulfilment_type is not None:
            rows = [o for o in rows if o.fulfilment_type == fulfilment_type]
        if q:
            needle = q.strip().lower()
            rows = [o for o in rows if needle in o.order_number.lower()]
        rows.sort(key=lambda o: (o.created_at, o.id), reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def get_order_item_by_id(
        self, order_id: UUID, item_id: UUID, *, for_update: bool = False
    ) -> OrderItemModel | None:
        _ = for_update
        return next(
            (
                i
                for i in self._orders_state.order_items
                if i.order_id == order_id and i.id == item_id
            ),
            None,
        )

    async def list_order_items(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[OrderItemModel]:
        _ = for_update
        items = [i for i in self._orders_state.order_items if i.order_id == order_id]
        items.sort(key=lambda i: i.id)
        return items

    async def count_order_items_by_order_ids(self, order_ids: Sequence[UUID]) -> dict[UUID, int]:
        counts: dict[UUID, int] = {}
        wanted = set(order_ids)
        for item in self._orders_state.order_items:
            if item.order_id in wanted:
                counts[item.order_id] = counts.get(item.order_id, 0) + 1
        return counts

    async def list_slots_by_ids(self, slot_ids: Sequence[UUID]) -> dict[UUID, Any]:
        return {
            sid: self._orders_state.slots[sid]
            for sid in slot_ids
            if sid in self._orders_state.slots
        }

    async def list_order_status_history(self, order_id: UUID) -> list[Any]:
        rows = [h for h in self._orders_state.status_history if h.order_id == order_id]
        rows.sort(key=lambda h: (h.created_at, h.id))
        return rows

    async def list_substitutions_for_order(self, order_id: UUID) -> list[SubstitutionRecordModel]:
        item_ids = {i.id for i in self._orders_state.order_items if i.order_id == order_id}
        rows = [s for s in self._orders_state.substitutions if s.order_item_id in item_ids]
        rows.sort(key=lambda s: s.created_at)
        return rows

    async def get_substitution_by_order_item_id(
        self, order_item_id: UUID
    ) -> SubstitutionRecordModel | None:
        return next(
            (s for s in self._orders_state.substitutions if s.order_item_id == order_item_id),
            None,
        )

    async def add_substitution_record(
        self, record: SubstitutionRecordModel
    ) -> SubstitutionRecordModel:
        self._orders_state.substitutions.append(record)
        return record

    async def get_product_by_id(self, product_id: UUID) -> ProductModel | None:
        return self._orders_state.products.get(product_id)

    async def list_delivery_attempts_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[DeliveryAttemptModel]:
        _ = for_update
        rows = [a for a in self._orders_state.delivery_attempts if a.order_id == order_id]
        rows.sort(key=lambda a: a.attempt_number)
        return rows

    async def add_delivery_attempt(self, attempt: DeliveryAttemptModel) -> DeliveryAttemptModel:
        self._orders_state.delivery_attempts.append(attempt)
        return attempt

    async def count_delivery_attempts_by_order_ids(
        self, order_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        wanted = set(order_ids)
        counts: dict[UUID, int] = {}
        for attempt in self._orders_state.delivery_attempts:
            if attempt.order_id in wanted:
                counts[attempt.order_id] = counts.get(attempt.order_id, 0) + 1
        return counts


def _seed_confirmed_order(
    state: _OrdersMemoryState,
    *,
    customer_profile_id: UUID,
    slot_id: UUID,
    product_a_id: UUID,
    product_b_id: UUID,
    with_promo: bool = False,
) -> tuple[UUID, UUID, UUID]:
    """Seed a realistic CONFIRMED order with committed inventory, payment, and optional promo."""
    order_id = uuid4()
    item_a_id = uuid4()
    item_b_id = uuid4()
    now = state.now

    # Reserve slot + deduct committed stock from on_hand_qty (already committed at confirmation)
    slot = state.slots[slot_id]
    slot.reserved_count += 1

    inv_a = state.inventory[product_a_id]
    inv_b = state.inventory[product_b_id]
    inv_a.on_hand_qty -= Decimal("2.000")
    inv_b.on_hand_qty -= Decimal("1.000")

    promo_id: UUID | None = None
    discount_total = Decimal("0.00")
    disc_a = Decimal("0.00")
    if with_promo:
        promo_id = uuid4()
        promo = PromotionModel(
            id=promo_id,
            code="SAVE5",
            discount_type=DiscountType.FIXED_AMOUNT.value,
            discount_value=Decimal("5.00"),
            min_order_eur=Decimal("10.00"),
            max_discount_eur=None,
            max_total_uses=100,
            max_uses_per_customer=1,
            current_uses=1,
            starts_at=now - timedelta(days=1),
            ends_at=now + timedelta(days=7),
            is_active=True,
        )
        state.promos["SAVE5"] = promo
        discount_total = Decimal("5.00")
        disc_a = Decimal("5.00")
        state.redemptions.append(
            PromotionRedemptionModel(
                id=uuid4(),
                promotion_id=promo_id,
                customer_id=customer_profile_id,
                order_id=order_id,
                discount_applied_eur=Decimal("5.00"),
                created_at=now,
            )
        )

    line_a_total = Decimal("10.00") - disc_a  # 2x 5.00 less discount
    line_b_total = Decimal("6.00")  # 1x 6.00
    delivery_fee = Decimal("4.99")
    total_amount = line_a_total + line_b_total + delivery_fee

    state.orders[order_id] = OrderModel(
        id=order_id,
        order_number=f"ORD-{str(order_id)[:8].upper()}",
        customer_id=customer_profile_id,
        slot_id=slot_id,
        promotion_id=promo_id,
        fulfilment_type=FulfilmentType.DELIVERY.value,
        status=OrderStatus.CONFIRMED.value,
        subtotal_incl_vat=Decimal("16.00"),
        discount_amount=discount_total,
        delivery_fee_incl_vat=delivery_fee,
        delivery_fee_vat=Decimal("0.93"),
        deposit_total=Decimal("0.00"),
        vat_total=Decimal("3.00"),
        total_amount=total_amount,
        customer_notes="Leave at porch",
        version=2,
        created_at=now,
        updated_at=now,
    )
    state.order_items.extend(
        [
            OrderItemModel(
                id=item_a_id,
                order_id=order_id,
                product_id=product_a_id,
                product_name_snapshot="Milk 2L",
                sku_snapshot="MILK-2L",
                tax_category_code_snapshot="ZERO",
                pricing_unit=PricingUnit.UNIT.value,
                ordered_qty=Decimal("2.000"),
                picked_qty=None,
                actual_weight_grams=None,
                unit_price_incl_vat=Decimal("5.00"),
                discount_allocated=disc_a,
                vat_rate=Decimal("0.0000"),
                vat_amount=Decimal("0.00"),
                deposit_amount=Decimal("0.00"),
                line_total=line_a_total,
                substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
                pick_status=PickStatus.PENDING.value,
            ),
            OrderItemModel(
                id=item_b_id,
                order_id=order_id,
                product_id=product_b_id,
                product_name_snapshot="Cola Pack",
                sku_snapshot="COLA-PK",
                tax_category_code_snapshot="STD",
                pricing_unit=PricingUnit.UNIT.value,
                ordered_qty=Decimal("1.000"),
                picked_qty=None,
                actual_weight_grams=None,
                unit_price_incl_vat=Decimal("6.00"),
                discount_allocated=Decimal("0.00"),
                vat_rate=Decimal("0.2300"),
                vat_amount=Decimal("1.12"),
                deposit_amount=Decimal("0.00"),
                line_total=line_b_total,
                substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
                pick_status=PickStatus.PENDING.value,
            ),
        ]
    )
    state.stock_reservations.extend(
        [
            StockReservationModel(
                id=uuid4(),
                order_id=order_id,
                product_id=product_a_id,
                qty=Decimal("2.000"),
                status=StockReservationStatus.COMMITTED.value,
                expires_at=now + timedelta(minutes=15),
                created_at=now,
            ),
            StockReservationModel(
                id=uuid4(),
                order_id=order_id,
                product_id=product_b_id,
                qty=Decimal("1.000"),
                status=StockReservationStatus.COMMITTED.value,
                expires_at=now + timedelta(minutes=15),
                created_at=now,
            ),
        ]
    )
    state.payments[order_id] = PaymentModel(
        id=uuid4(),
        order_id=order_id,
        stripe_payment_intent_id=f"pi_{order_id}",
        status=PaymentStatus.SUCCEEDED.value,
        amount_authorized=total_amount,
        amount_captured=total_amount,
        amount_refunded=Decimal("0.00"),
        currency="EUR",
        created_at=now,
        updated_at=now,
    )
    return order_id, item_a_id, item_b_id


class _RecordingStripeGateway(_MockStripeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.refunds_created: list[dict[str, Any]] = []

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> Any:
        result = await super().create_refund(
            payment_intent_id=payment_intent_id,
            amount_cents=amount_cents,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        self.refunds_created.append(
            {
                "payment_intent_id": payment_intent_id,
                "amount_cents": amount_cents,
                "reason": reason,
                "idempotency_key": idempotency_key,
            }
        )
        return result


def _build_service(
    state: _OrdersMemoryState, gateway: _RecordingStripeGateway | None = None
) -> tuple[OrdersService, _RecordingStripeGateway]:
    gw = gateway or _RecordingStripeGateway()
    svc = OrdersService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    return svc, gw


@pytest.mark.unit
def test_order_fsm_enforces_allowed_transitions_and_blocks_post_pack_admin_patch() -> None:
    assert (
        validate_order_transition(OrderStatus.CONFIRMED, OrderStatus.PICKING) == OrderStatus.PICKING
    )
    assert validate_order_transition(OrderStatus.PICKING, OrderStatus.PACKED) == OrderStatus.PACKED

    with pytest.raises(InvalidOrderStateTransitionError):
        validate_order_transition(OrderStatus.CONFIRMED, OrderStatus.DELIVERED)
    with pytest.raises(InvalidOrderStateTransitionError):
        validate_order_transition(
            OrderStatus.PACKED,
            OrderStatus.OUT_FOR_DELIVERY,
            allowed_map=ADMIN_PATCH_ALLOWED_TRANSITIONS,
        )
    with pytest.raises(InvalidOrderStateTransitionError):
        validate_order_transition(
            OrderStatus.PACKED,
            OrderStatus.CANCELLED,
            allowed_map=ADMIN_PATCH_ALLOWED_TRANSITIONS,
        )


@pytest.mark.unit
async def test_customer_self_cancel_before_cutoff_releases_slot_stock_promo_and_refunds() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
        with_promo=True,
    )
    before_a = state.inventory[prod_a_id].on_hand_qty
    before_b = state.inventory[prod_b_id].on_hand_qty
    svc, gw = _build_service(state)

    detail = await svc.cancel_customer_order(
        user_id, order_id, CustomerOrderCancelRequest(reason="Bought locally")
    )

    assert detail.status == OrderStatus.CANCELLED
    assert detail.version == 3
    assert state.slots[deliv_slot_id].reserved_count == 0
    assert state.inventory[prod_a_id].on_hand_qty == before_a + Decimal("2.000")
    assert state.inventory[prod_b_id].on_hand_qty == before_b + Decimal("1.000")
    assert all(r.status == StockReservationStatus.RELEASED.value for r in state.stock_reservations)
    assert state.promos["SAVE5"].current_uses == 0
    assert state.redemptions == []
    assert detail.payment is not None
    assert detail.payment.status == PaymentStatus.REFUNDED
    assert detail.payment.amount_refunded == detail.total_amount
    assert len(gw.refunds_created) == 1
    assert any(
        m.reason == InventoryMovementReason.ORDER_CANCEL.value for m in state.inventory_movements
    )
    assert any(j.dedupe_key == f"order_cancelled:{order_id}" for j in state.outbox_jobs)


@pytest.mark.unit
async def test_customer_self_cancel_rejects_after_cutoff_wrong_state_and_idor() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    svc, _ = _build_service(state)

    # IDOR check
    with pytest.raises(NotFoundError):
        await svc.cancel_customer_order(uuid4(), order_id, CustomerOrderCancelRequest())

    # Cutoff passed check
    state.slots[deliv_slot_id].cutoff_at = state.now
    with pytest.raises(ConflictError) as cutoff_exc:
        await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())
    assert cutoff_exc.value.code == "CANCELLATION_CUTOFF_PASSED"

    # Non-CONFIRMED check
    state.slots[deliv_slot_id].cutoff_at = state.now + timedelta(hours=2)
    state.orders[order_id].status = OrderStatus.PICKING.value
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())


@pytest.mark.unit
async def test_customer_self_cancel_keeps_pending_refund_when_stripe_unavailable() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    gw = _RecordingStripeGateway()
    gw.refund_uncertain = True
    svc, _ = _build_service(state, gw)

    detail = await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())

    assert detail.status == OrderStatus.CANCELLED
    assert state.slots[deliv_slot_id].reserved_count == 0
    assert detail.payment is not None
    assert detail.payment.status == PaymentStatus.SUCCEEDED
    assert len(detail.payment.refunds) == 1
    assert detail.payment.refunds[0].status == RefundStatus.PENDING


@pytest.mark.unit
async def test_substitution_deltas_stock_order_and_pack_reconciliation() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    # Add two substitute products: one cheaper (€3.50/unit -> €7.00 for qty 2 -> refund €3.00)
    # and one costlier (€8.00/unit vs €6.00 -> €0.00 store-absorbed delta)
    sub_cheap_id = uuid4()
    sub_costly_id = uuid4()
    cat_id = next(iter(state.categories.keys()))
    tax_id = next(iter(state.tax_categories.keys()))
    for pid, sku, name, price in [
        (sub_cheap_id, "SUB-CHEAP", "Oat Milk 2L", Decimal("3.50")),
        (sub_costly_id, "SUB-COSTLY", "Craft Cola Pack", Decimal("8.00")),
    ]:
        state.products[pid] = ProductModel(
            id=pid,
            category_id=cat_id,
            tax_category_id=tax_id,
            sku=sku,
            name=name,
            slug=sku.lower(),
            pricing_unit=PricingUnit.UNIT.value,
            unit_display_label="each",
            unit_price_incl_vat=price,
            deposit_amount_eur=Decimal("0.00"),
            is_active=True,
        )
        from app.modules.inventory.models import InventoryItemModel

        state.inventory[pid] = InventoryItemModel(
            product_id=pid,
            on_hand_qty=Decimal("10.000"),
            reserved_qty=Decimal("0.000"),
            low_stock_threshold=Decimal("2.000"),
            version=1,
            updated_at=state.now,
        )

    staff_id = uuid4()
    svc, gw = _build_service(state)

    # Start picking
    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    # Substitute item_a (qty 2, line_total 10.00) with sub_cheap (7.00 -> refund_delta 3.00)
    state.lock_trace.clear()
    await svc.substitute_order_item(
        order_id,
        item_a_id,
        OrderItemSubstituteRequest(substitute_product_id=sub_cheap_id),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert [t for t in state.lock_trace if t.startswith("lock_inventory:")] == [
        f"lock_inventory:{pid}" for pid in sorted({prod_a_id, sub_cheap_id})
    ]

    # Attempting to pack before resolving item_b fails
    with pytest.raises(ConflictError) as unresolved_exc:
        await svc.transition_order_status(
            order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert unresolved_exc.value.code == "UNRESOLVED_ORDER_ITEMS"

    # Substitute item_b (qty 1, line_total 6.00) with sub_costly (8.00 -> €0.00 refund delta)
    await svc.substitute_order_item(
        order_id,
        item_b_id,
        OrderItemSubstituteRequest(substitute_product_id=sub_costly_id),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    packed = await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    assert packed.status == OrderStatus.PACKED
    assert packed.items[0].pick_status in (PickStatus.SUBSTITUTED, PickStatus.PICKED)
    by_id = {i.id: i for i in packed.items}
    sub_a = by_id[item_a_id].substitution
    sub_b = by_id[item_b_id].substitution
    assert sub_a is not None
    assert sub_a.refund_delta_eur == Decimal("3.00")
    assert sub_b is not None
    assert sub_b.refund_delta_eur == Decimal("0.00")
    assert packed.payment is not None
    assert packed.payment.status == PaymentStatus.PARTIALLY_REFUNDED
    assert packed.payment.amount_refunded == Decimal("3.00")
    assert len(gw.refunds_created) == 1
    assert gw.refunds_created[0]["amount_cents"] == 300
    assert gw.refunds_created[0]["reason"] == "PICKING_ADJUSTMENT"


@pytest.mark.unit
async def test_all_items_out_of_stock_blocks_pack_and_store_cancel_refunds_full_order() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    orig_a_on_hand = state.inventory[prod_a_id].on_hand_qty + Decimal("2.000")
    orig_b_on_hand = state.inventory[prod_b_id].on_hand_qty + Decimal("1.000")
    staff_id = uuid4()
    svc, gw = _build_service(state)

    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.pick_order_item(
        order_id,
        item_a_id,
        OrderItemPickRequest(action=OrderItemPickAction.OUT_OF_STOCK),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.pick_order_item(
        order_id,
        item_b_id,
        OrderItemPickRequest(action=OrderItemPickAction.OUT_OF_STOCK),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    with pytest.raises(ConflictError) as pack_exc:
        await svc.transition_order_status(
            order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert pack_exc.value.code == "ALL_ITEMS_OUT_OF_STOCK"

    # Store cancels -> full refund (includes delivery fee), does NOT double-return stock!
    cancelled = await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(
            to_status=OrderStatus.CANCELLED, reason="All stock depleted"
        ),
        actor_user_id=staff_id,
        actor_role="STORE_MANAGER",
    )
    assert cancelled.status == OrderStatus.CANCELLED
    assert state.inventory[prod_a_id].on_hand_qty == orig_a_on_hand
    assert state.inventory[prod_b_id].on_hand_qty == orig_b_on_hand
    assert state.slots[deliv_slot_id].reserved_count == 0
    assert cancelled.payment is not None
    assert cancelled.payment.status == PaymentStatus.REFUNDED
    assert cancelled.payment.amount_refunded == cancelled.total_amount
    assert gw.refunds_created[0]["reason"] == "STORE_CANCEL"


@pytest.mark.unit
async def test_substitution_guards_respect_pref_inactive_same_product_and_stock() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    staff_id = uuid4()
    svc, _ = _build_service(state)
    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    # Same product rejected
    with pytest.raises(ValidationDomainError):
        await svc.substitute_order_item(
            order_id,
            item_a_id,
            OrderItemSubstituteRequest(substitute_product_id=prod_a_id),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )

    # Customer opted for REFUND only -> blocked
    item_b = next(i for i in state.order_items if i.id == item_b_id)
    item_b.substitution_pref = SubstitutionPreference.REFUND.value
    with pytest.raises(ConflictError) as pref_exc:
        await svc.substitute_order_item(
            order_id,
            item_b_id,
            OrderItemSubstituteRequest(substitute_product_id=prod_a_id),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert pref_exc.value.code == "SUBSTITUTION_NOT_ALLOWED"

    # Insufficient stock on substitute
    state.inventory[prod_b_id].on_hand_qty = Decimal("0.000")
    with pytest.raises(InsufficientStockError):
        await svc.substitute_order_item(
            order_id,
            item_a_id,
            OrderItemSubstituteRequest(substitute_product_id=prod_b_id),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )


@pytest.mark.unit
async def test_partial_pick_and_substitute_quantity_override_preserve_exact_refunds() -> None:
    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    # item_a: ordered 2 @ €5.00 = €10.00. Pick only 1 -> returns 1 to stock, refunds €5.00.
    # item_b: ordered 1 @ €6.00. Sub with qty 2 of €2.50 = €5.00 -> €1.00 delta.
    sub_multi_id = uuid4()
    cat_id = next(iter(state.categories.keys()))
    tax_id = next(iter(state.tax_categories.keys()))
    state.products[sub_multi_id] = ProductModel(
        id=sub_multi_id,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="SMALL-COLA",
        name="Single Cola Can",
        slug="single-cola-can",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="each",
        unit_price_incl_vat=Decimal("2.50"),
        deposit_amount_eur=Decimal("0.00"),
        is_active=True,
    )
    from app.modules.inventory.models import InventoryItemModel

    state.inventory[sub_multi_id] = InventoryItemModel(
        product_id=sub_multi_id,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("1.000"),
        version=1,
        updated_at=state.now,
    )

    before_a = state.inventory[prod_a_id].on_hand_qty
    before_b = state.inventory[prod_b_id].on_hand_qty
    staff_id = uuid4()
    svc, gw = _build_service(state)

    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.pick_order_item(
        order_id,
        item_a_id,
        OrderItemPickRequest(action=OrderItemPickAction.PICKED, picked_qty=Decimal("1.000")),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.substitute_order_item(
        order_id,
        item_b_id,
        OrderItemSubstituteRequest(
            substitute_product_id=sub_multi_id,
            substitute_qty=Decimal("2.000"),
            reason="Multi-pack unavailable; swapped 2 singles",
        ),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    packed = await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    assert state.inventory[prod_a_id].on_hand_qty == before_a + Decimal("1.000")
    assert state.inventory[prod_b_id].on_hand_qty == before_b + Decimal("1.000")
    assert state.inventory[sub_multi_id].on_hand_qty == Decimal("8.000")
    by_id = {i.id: i for i in packed.items}
    assert by_id[item_a_id].ordered_qty == Decimal("2.000")
    assert by_id[item_a_id].picked_qty == Decimal("1.000")
    assert by_id[item_a_id].line_total == Decimal("10.00")
    assert by_id[item_b_id].ordered_qty == Decimal("1.000")
    assert by_id[item_b_id].picked_qty == Decimal("2.000")
    assert packed.payment is not None
    assert packed.payment.amount_refunded == Decimal("6.00")
    assert packed.payment.status == PaymentStatus.PARTIALLY_REFUNDED
    assert gw.refunds_created[0]["amount_cents"] == 600


@pytest.mark.unit
async def test_discounted_drs_short_pick_and_substitution_reconcile_to_captured_payment() -> None:
    from app.modules.inventory.models import InventoryItemModel

    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    # Reconfigure order lines with promo discounts + DRS deposits to test full accounting:
    # Line A: 3 units @ €5.00 = €15.00 gross, €3.00 promo discount, €0.45 DRS (€0.15/unit) -> €12.45
    # Line B: 2 units @ €6.00 = €12.00 gross, €2.00 promo discount, €0.50 DRS (€0.25/unit) -> €10.50
    # Delivery fee = €4.99 -> total captured = €27.94.
    by_item = {i.id: i for i in state.order_items if i.order_id == order_id}
    item_a = by_item[item_a_id]
    item_b = by_item[item_b_id]
    item_a.ordered_qty = Decimal("3.000")
    item_a.discount_allocated = Decimal("3.00")
    item_a.deposit_amount = Decimal("0.45")
    item_a.line_total = Decimal("12.45")
    item_b.ordered_qty = Decimal("2.000")
    item_b.discount_allocated = Decimal("2.00")
    item_b.deposit_amount = Decimal("0.50")
    item_b.line_total = Decimal("10.50")
    order = state.orders[order_id]
    order.subtotal_incl_vat = Decimal("27.00")
    order.discount_amount = Decimal("5.00")
    order.deposit_total = Decimal("0.95")
    order.total_amount = Decimal("27.94")
    state.payments[order_id].amount_authorized = Decimal("27.94")
    state.payments[order_id].amount_captured = Decimal("27.94")
    for res in state.stock_reservations:
        if res.product_id == prod_a_id:
            res.qty = Decimal("3.000")
        elif res.product_id == prod_b_id:
            res.qty = Decimal("2.000")

    # Add DRS-bearing cheaper substitute (€4.00/unit + €0.15 DRS -> qty 2 gross = €8.30)
    sub_drs_id = uuid4()
    cat_id = next(iter(state.categories.keys()))
    tax_id = next(iter(state.tax_categories.keys()))
    state.products[sub_drs_id] = ProductModel(
        id=sub_drs_id,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="DRS-SUB",
        name="Alt Cola 2pk (DRS)",
        slug="alt-cola-2pk-drs",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="each",
        unit_price_incl_vat=Decimal("4.00"),
        deposit_amount_eur=Decimal("0.15"),
        is_active=True,
    )
    state.inventory[sub_drs_id] = InventoryItemModel(
        product_id=sub_drs_id,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("1.000"),
        version=1,
        updated_at=state.now,
    )

    staff_id = uuid4()
    svc, _ = _build_service(state)
    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    # Short-pick item_a (2 of 3): fulfilled €8.30 (2x(€4.00+€0.15)), refund €4.15
    await svc.pick_order_item(
        order_id,
        item_a_id,
        OrderItemPickRequest(action=OrderItemPickAction.PICKED, picked_qty=Decimal("2.000")),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    # Substitute item_b (net paid €10.50 incl €0.50 DRS & €2.00 promo) with DRS sub (€8.30) -> €2.20
    await svc.substitute_order_item(
        order_id,
        item_b_id,
        OrderItemSubstituteRequest(substitute_product_id=sub_drs_id),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    packed = await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert packed.payment is not None
    # Total refund = €4.15 + €2.20 = €6.35; never exceeds lines charged; remaining = €21.59
    # Reconciles: fulfilled A (€8.30) + fulfilled sub B (€8.30) + delivery (€4.99) = €21.59!
    assert packed.payment.amount_refunded == Decimal("6.35")
    assert (packed.payment.amount_captured - packed.payment.amount_refunded) == Decimal("21.59")
    sub_audit = next(a for a in state.audit_logs if a.action == "ORDER_ITEM_SUBSTITUTED")
    assert sub_audit.after_state is not None
    assert sub_audit.after_state["pricing_policy"] == "NET_PAID_VS_SUBSTITUTE_GROSS"
    assert sub_audit.after_state["substitute_deposit_eur"] == "0.30"
    assert sub_audit.after_state["retained_line_charge_eur"] == "8.30"


@pytest.mark.unit
async def test_customer_cancel_rejects_missing_slot_and_refund_lease_prevents_race() -> None:
    from app.modules.payments.service import PaymentLifecycleService

    state = _OrdersMemoryState(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    svc, _ = _build_service(state)

    # Missing slot must raise controlled conflict error rather than bypassing cutoff
    saved_slot = state.slots.pop(deliv_slot_id)
    with pytest.raises(ConflictError) as missing_exc:
        await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())
    assert missing_exc.value.code == "FULFILMENT_SLOT_MISSING"
    state.slots[deliv_slot_id] = saved_slot

    # Cancel when Stripe fails -> refund stays PENDING with lease released -> recovery reconciles
    gw = _RecordingStripeGateway()
    gw.refund_uncertain = True
    svc_fail, _ = _build_service(state, gw)
    cancelled = await svc_fail.cancel_customer_order(
        user_id, order_id, CustomerOrderCancelRequest()
    )
    refund_row = next(r for r in state.refunds if r.order_id == order_id)
    assert refund_row.status == RefundStatus.PENDING.value
    assert refund_row.locked_by is None
    assert refund_row.lease_expires_at is None
    assert cancelled.payment is not None
    assert cancelled.payment.refunds[0].status == RefundStatus.PENDING

    # Re-attach an active direct lease -> recovery worker must skip while lease is active
    refund_row.locked_by = "direct:in-flight"
    refund_row.lease_expires_at = state.now + timedelta(minutes=10)
    gw.refund_uncertain = False
    state.now = state.now + timedelta(minutes=2)
    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=gw,
        webhook_secret="whsec_test",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    skipped_summary = await payment_svc.recover_stale_payments()
    assert skipped_summary.reconciled_pending_refunds == 0

    # Advance clock past lease expiry -> recovery claims & completes refund cleanly
    state.now = state.now + timedelta(minutes=10)
    ok_summary = await payment_svc.recover_stale_payments()
    assert ok_summary.reconciled_pending_refunds == 1
    assert state.payments[order_id].status == PaymentStatus.REFUNDED.value
    assert refund_row.locked_by is None
    assert refund_row.lease_expires_at is None


class _CustomRefundOutcomeGateway(_RecordingStripeGateway):
    def __init__(self, *, refund_status: str, amount_delta_cents: int = 0) -> None:
        super().__init__()
        self._refund_status = refund_status
        self._amount_delta_cents = amount_delta_cents

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> Any:
        from app.modules.checkout.gateway import StripeRefundResult

        self.refunds_created.append(
            {
                "payment_intent_id": payment_intent_id,
                "amount_cents": amount_cents,
                "reason": reason,
                "idempotency_key": idempotency_key,
            }
        )
        return StripeRefundResult(
            stripe_refund_id=f"re_custom_{len(self.refunds_created)}",
            status=self._refund_status,
            amount_cents=amount_cents + self._amount_delta_cents,
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("provider_status", "amount_delta_cents", "expected_status", "expected_audit_prefix"),
    [
        ("pending", 0, RefundStatus.PENDING, "REFUND_PENDING_"),
        ("failed", 0, RefundStatus.FAILED, "REFUND_FAILED_"),
        ("canceled", 0, RefundStatus.FAILED, "REFUND_FAILED_"),
        ("succeeded", -100, RefundStatus.PENDING, "REFUND_AMOUNT_MISMATCH_"),
    ],
)
async def test_orders_execute_refund_classifies_pending_failed_and_amount_mismatch(
    provider_status: str,
    amount_delta_cents: int,
    expected_status: RefundStatus,
    expected_audit_prefix: str,
) -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )

    gw = _CustomRefundOutcomeGateway(
        refund_status=provider_status,
        amount_delta_cents=amount_delta_cents,
    )
    svc, _ = _build_service(state, gw)

    cancelled = await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())

    assert cancelled.payment is not None
    assert cancelled.payment.amount_refunded == Decimal("0.00")
    assert cancelled.payment.status == PaymentStatus.SUCCEEDED
    refund_row = next(r for r in state.refunds if r.order_id == order_id)
    assert refund_row.status == expected_status.value
    if amount_delta_cents != 0:
        assert refund_row.locked_by == "quarantine:amount_mismatch"
    else:
        assert refund_row.locked_by is None
    assert refund_row.lease_expires_at is None
    if expected_status == RefundStatus.PENDING and amount_delta_cents == 0:
        assert refund_row.stripe_refund_id == "re_custom_1"
    if amount_delta_cents != 0:
        assert refund_row.stripe_refund_id is None

    assert any(a.action == f"{expected_audit_prefix}CUSTOMER_SELF_CANCEL" for a in state.audit_logs)
    assert not any(job.payload.get("event") == "ORDER_CANCELLED" for job in state.outbox_jobs)


@pytest.mark.unit
async def test_picking_adjustment_refund_outbox_email_renders_clean_template() -> None:
    from app.modules.notifications.dispatchers import render_outbox_email

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    staff_id = uuid4()
    svc, _ = _build_service(state)

    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.pick_order_item(
        order_id,
        item_a_id,
        OrderItemPickRequest(action=OrderItemPickAction.PICKED, picked_qty=Decimal("1.000")),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.pick_order_item(
        order_id,
        item_b_id,
        OrderItemPickRequest(action=OrderItemPickAction.PICKED, picked_qty=Decimal("1.000")),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )

    expected_dedupe_key = f"picking_adjustment_refund:{order_id}"
    adjustment_jobs = [job for job in state.outbox_jobs if job.dedupe_key == expected_dedupe_key]
    assert len(adjustment_jobs) == 1
    rendered = render_outbox_email(
        adjustment_jobs[0].job_type,
        adjustment_jobs[0].payload,
        outbox_encryption_key="test-key-not-used",
    )
    assert "Store notification" not in rendered.subject
    assert "{" not in rendered.body_text
    assert "partial refund of EUR 5.00" in rendered.body_text


@pytest.mark.unit
async def test_orders_refund_distinguishes_definitive_rejection_from_uncertain_transport() -> None:
    from app.core.exceptions import ExternalServiceUnavailableError, ValidationDomainError
    from app.modules.payments.service import PaymentLifecycleService

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_def_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )

    class _OutcomeSwitchGateway(_RecordingStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.mode: str = "definitive_reject"

        async def create_refund(
            self,
            *,
            payment_intent_id: str,
            amount_cents: int,
            reason: str,
            idempotency_key: str,
        ) -> Any:
            if self.mode == "definitive_reject":
                raise ValidationDomainError(
                    "Charge already refunded", code="STRIPE_REFUND_REJECTED"
                )
            if self.mode == "uncertain_timeout":
                self.refund_calls += 1
                # Simulate Stripe having recorded the refund despite client timeout
                from app.modules.checkout.gateway import StripeRefundSnapshot

                snap = StripeRefundSnapshot(
                    stripe_refund_id=f"re_timeout_{idempotency_key}",
                    payment_intent_id=payment_intent_id,
                    status="succeeded",
                    amount_cents=amount_cents,
                    currency="EUR",
                    idempotency_key_metadata=idempotency_key,
                )
                self.refunds[snap.stripe_refund_id] = snap
                self.refunds_by_idempotency_key[idempotency_key] = snap
                raise ExternalServiceUnavailableError(
                    "Read timeout waiting for Stripe refund response",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            return await super().create_refund(
                payment_intent_id=payment_intent_id,
                amount_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key,
            )

    gw = _OutcomeSwitchGateway()
    svc, _ = _build_service(state, gw)

    # 1. Definitive rejection marks refund FAILED immediately without transport retry
    await svc.cancel_customer_order(user_id, order_def_id, CustomerOrderCancelRequest())
    def_refund = next(r for r in state.refunds if r.order_id == order_def_id)
    assert def_refund.status == RefundStatus.FAILED.value
    assert def_refund.locked_by is None
    assert state.payments[order_def_id].amount_refunded == Decimal("0.00")

    # 2. Uncertain transport outcome preserves PENDING + released lease, reconciled without dupes
    order_unc_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    gw.mode = "uncertain_timeout"
    await svc.cancel_customer_order(user_id, order_unc_id, CustomerOrderCancelRequest())
    unc_refund = next(r for r in state.refunds if r.order_id == order_unc_id)
    assert unc_refund.status == RefundStatus.PENDING.value
    assert unc_refund.locked_by is None
    assert state.payments[order_unc_id].amount_refunded == Decimal("0.00")
    calls_after_timeout = gw.refund_calls

    state.now = now + timedelta(minutes=5)
    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=gw,
        webhook_secret="whsec_unit_test_secret_1234567890",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    summary = await payment_svc.recover_stale_payments()
    assert summary.reconciled_pending_refunds == 1
    assert gw.refund_calls == calls_after_timeout
    assert gw.find_refund_by_idempotency_calls == 1
    assert unc_refund.status == RefundStatus.SUCCEEDED.value
    assert state.payments[order_unc_id].status == PaymentStatus.REFUNDED.value
    assert any(j.dedupe_key == f"order_cancelled:{order_unc_id}" for j in state.outbox_jobs)


@pytest.mark.unit
async def test_cancel_confirmed_order_after_partial_refund_refunds_only_remaining_balance() -> None:
    from app.modules.payments.models import RefundModel

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    payment = state.payments[order_id]
    # Simulate an earlier €5.00 goodwill partial manual refund on captured order payment
    prior_refund = RefundModel(
        id=uuid4(),
        payment_id=payment.id,
        order_id=order_id,
        stripe_refund_id="re_prior_goodwill",
        amount=Decimal("5.00"),
        reason="Goodwill partial refund",
        status=RefundStatus.SUCCEEDED.value,
        initiated_by_user_id=uuid4(),
        created_at=now,
    )
    state.refunds.append(prior_refund)
    payment.amount_refunded = Decimal("5.00")
    payment.status = PaymentStatus.PARTIALLY_REFUNDED.value

    gw = _RecordingStripeGateway()
    svc, _ = _build_service(state, gw)

    cancelled = await svc.cancel_customer_order(user_id, order_id, CustomerOrderCancelRequest())
    assert cancelled.status == OrderStatus.CANCELLED
    assert cancelled.payment is not None
    assert cancelled.payment.status == PaymentStatus.REFUNDED
    assert cancelled.payment.amount_refunded == payment.amount_captured
    assert len(gw.refunds_created) == 1
    expected_remaining_cents = int((payment.amount_captured - Decimal("5.00")) * 100)
    assert gw.refunds_created[0]["amount_cents"] == expected_remaining_cents

    # Pending refund on an order must block cancellation until converged
    order_pending_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    state.refunds.append(
        RefundModel(
            id=uuid4(),
            payment_id=state.payments[order_pending_id].id,
            order_id=order_pending_id,
            stripe_refund_id="re_inflight",
            amount=Decimal("4.00"),
            reason="In flight",
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=uuid4(),
            created_at=now,
        )
    )
    with pytest.raises(ConflictError) as pending_exc:
        await svc.cancel_customer_order(user_id, order_pending_id, CustomerOrderCancelRequest())
    assert pending_exc.value.code == "PENDING_REFUND_IN_PROGRESS"


@pytest.mark.unit
async def test_picker_staff_cannot_store_cancel_order_via_status_transition() -> None:
    from app.core.exceptions import PermissionDeniedError

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    _user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    picker_id = uuid4()
    svc, gw = _build_service(state)

    with pytest.raises(PermissionDeniedError) as exc_info:
        await svc.transition_order_status(
            order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.CANCELLED, reason="Attempt"),
            actor_user_id=picker_id,
            actor_role="PICKER_STAFF",
        )
    assert exc_info.value.code == "INSUFFICIENT_PERMISSIONS"
    assert state.orders[order_id].status == OrderStatus.CONFIRMED.value
    assert len(gw.refunds_created) == 0

    with pytest.raises(NotFoundError):
        await svc.cancel_customer_order(
            picker_id,
            order_id,
            CustomerOrderCancelRequest(reason="Attempt via customer cancel"),
        )
    assert state.orders[order_id].status == OrderStatus.CONFIRMED.value

    async with svc._uow_factory() as uow:
        repo = svc._repo_factory(uow.session)
        with pytest.raises(PermissionDeniedError) as tx_exc:
            await svc._cancel_order_in_tx(
                repo,
                order=state.orders[order_id],
                slot=state.slots[deliv_slot_id],
                now=now,
                actor_user_id=picker_id,
                actor_role="PICKER_STAFF",
                refund_reason="STORE_CANCEL",
                audit_action="ORDER_STORE_CANCELLED",
                history_reason="Direct internal attempt",
                ip_address=None,
                request_id=None,
            )
        assert tx_exc.value.code == "INSUFFICIENT_PERMISSIONS"
        assert state.orders[order_id].status == OrderStatus.CONFIRMED.value

    cancelled = await svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.CANCELLED, reason="Manager cancel"),
        actor_user_id=uuid4(),
        actor_role="ADMIN",
    )
    assert cancelled.status == OrderStatus.CANCELLED
    assert len(gw.refunds_created) == 1
