from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, InvalidOrderStateTransitionError, NotFoundError
from app.modules.delivery.schemas import (
    DeliveryCompleteRequest,
    DeliveryCompletionOutcome,
    DeliveryDispatchRequest,
)
from app.modules.delivery.service import DeliveryService
from app.modules.orders.models import (
    DeliveryAttemptOutcome,
    DeliveryFulfilmentModel,
    DeliveryFulfilmentStatus,
    OrderModel,
    OrderStatus,
)
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType

from tests.unit.test_checkout_service import _seed_checkout_world
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
    _seed_confirmed_order,
)


class _MemoryDeliveryRepo(_MemoryOrdersRepo):
    async def get_delivery_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> DeliveryFulfilmentModel | None:
        if for_update:
            self._state.lock_trace.append("lock_delivery_fulfilment")
        return self._state.delivery_fulfilments.get(order_id)

    async def list_delivery_manifest(
        self,
        *,
        slot_id: UUID | None = None,
        delivery_status: str | None = None,
        order_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[OrderModel, DeliveryFulfilmentModel, FulfilmentSlotModel]], int]:
        rows: list[tuple[OrderModel, DeliveryFulfilmentModel, FulfilmentSlotModel]] = []
        for order in self._state.orders.values():
            if order.fulfilment_type != FulfilmentType.DELIVERY.value:
                continue
            if order_status is not None:
                if order.status != order_status:
                    continue
            elif order.status in (OrderStatus.PENDING_PAYMENT.value, OrderStatus.CANCELLED.value):
                continue
            if slot_id is not None and order.slot_id != slot_id:
                continue
            delivery = self._state.delivery_fulfilments.get(order.id)
            slot = self._state.slots.get(order.slot_id)
            if delivery is None or slot is None:
                continue
            if delivery_status is not None and delivery.status != delivery_status:
                continue
            rows.append((order, delivery, slot))

        rows.sort(
            key=lambda entry: (
                entry[2].starts_at,
                entry[1].eircode,
                entry[0].created_at,
                entry[0].id,
            )
        )
        return rows[offset : offset + limit], len(rows)


def _seed_packed_delivery_order(
    state: _OrdersMemoryState,
    *,
    eircode: str = "D02XY12",
    slot_id: UUID | None = None,
    status: OrderStatus = OrderStatus.PACKED,
    delivery_status: DeliveryFulfilmentStatus = DeliveryFulfilmentStatus.PENDING,
) -> UUID:
    _, _, default_slot_id, _, prod_a_id, prod_b_id = (
        (None, None, None, None, None, None) if state.products else _seed_checkout_world(state)
    )
    resolved_slot_id = slot_id or default_slot_id or next(iter(state.slots.keys()))
    profile_id = next(iter(state.profiles.values())).id
    prod_iter = iter(state.products.keys())
    first_prod = next(prod_iter)
    second_prod = next(prod_iter)
    pa = prod_a_id or first_prod
    pb = prod_b_id or second_prod
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=resolved_slot_id,
        product_a_id=pa,
        product_b_id=pb,
    )
    state.orders[order_id].status = status.value
    state.delivery_fulfilments[order_id] = DeliveryFulfilmentModel(
        id=uuid4(),
        order_id=order_id,
        recipient_name="Aoife Murphy",
        phone="+353871234567",
        line_1="14 Baggot Street Lower",
        line_2=None,
        city="Dublin",
        county="Dublin",
        eircode=eircode,
        delivery_notes="Ring bell twice",
        driver_name=None,
        status=delivery_status.value,
    )
    return order_id


def _build_delivery_service(state: _OrdersMemoryState) -> DeliveryService:
    return DeliveryService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryDeliveryRepo(state),
        now_fn=lambda: state.now,
    )


@pytest.mark.unit
async def test_manifest_lists_routes_sorted_by_slot_and_eircode_and_filters_statuses() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_d04 = _seed_packed_delivery_order(state, eircode="D04ZZ99")
    slot_id = state.orders[order_d04].slot_id
    order_d02 = _seed_packed_delivery_order(state, eircode="D02AA11", slot_id=slot_id)
    # Cancelled and PENDING_PAYMENT orders excluded by default
    _cancelled = _seed_packed_delivery_order(
        state, eircode="D01XX00", slot_id=slot_id, status=OrderStatus.CANCELLED
    )
    svc = _build_delivery_service(state)

    manifest = await svc.get_manifest(slot_id=slot_id)
    assert manifest.total == 2
    assert [item.order_id for item in manifest.items] == [order_d02, order_d04]
    assert manifest.items[0].item_count == 2
    assert manifest.items[0].delivery_status == DeliveryFulfilmentStatus.PENDING


@pytest.mark.unit
async def test_dispatch_delivered_failed_and_redelivery_lifecycle() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_delivery_order(state, status=OrderStatus.PACKED)
    staff_id = uuid4()
    svc = _build_delivery_service(state)

    # 1. Dispatch PACKED -> OUT_FOR_DELIVERY
    dispatched = await svc.dispatch_order(
        order_id,
        DeliveryDispatchRequest(driver_name="Sean Gallagher", note="Van 2 loaded"),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert dispatched.status == OrderStatus.OUT_FOR_DELIVERY
    assert dispatched.version == 3
    assert dispatched.delivery_fulfilment is not None
    assert dispatched.delivery_fulfilment.status == DeliveryFulfilmentStatus.OUT_FOR_DELIVERY
    assert dispatched.delivery_fulfilment.driver_name == "Sean Gallagher"
    assert dispatched.delivery_fulfilment.dispatched_at == now
    assert any(
        j.dedupe_key is not None and j.dedupe_key.startswith(f"order_out_for_delivery:{order_id}")
        for j in state.outbox_jobs
    )

    # 2. Failed delivery attempt keeps order OUT_FOR_DELIVERY and sets delivery_fulfilment FAILED
    state.now = now + timedelta(minutes=30)
    failed = await svc.complete_order(
        order_id,
        DeliveryCompleteRequest(outcome=DeliveryCompletionOutcome.FAILED, reason="No answer"),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert failed.status == OrderStatus.OUT_FOR_DELIVERY
    assert failed.version == 4
    assert failed.delivery_fulfilment is not None
    assert failed.delivery_fulfilment.status == DeliveryFulfilmentStatus.FAILED
    assert failed.delivery_fulfilment.delivered_at is None

    # 3. Re-dispatch allowed when OUT_FOR_DELIVERY + delivery FAILED
    state.now = now + timedelta(minutes=60)
    redispatched = await svc.dispatch_order(
        order_id,
        DeliveryDispatchRequest(driver_name="Niamh Byrne"),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert redispatched.delivery_fulfilment is not None
    assert redispatched.delivery_fulfilment.status == DeliveryFulfilmentStatus.OUT_FOR_DELIVERY
    assert redispatched.delivery_fulfilment.driver_name == "Niamh Byrne"

    # 4. Complete as DELIVERED -> terminal DELIVERED state
    state.now = now + timedelta(minutes=80)
    delivered = await svc.complete_order(
        order_id,
        DeliveryCompleteRequest(outcome=DeliveryCompletionOutcome.DELIVERED),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert delivered.status == OrderStatus.DELIVERED
    assert delivered.delivery_fulfilment is not None
    assert delivered.delivery_fulfilment.status == DeliveryFulfilmentStatus.DELIVERED
    assert delivered.delivery_fulfilment.delivered_at == state.now
    assert len(delivered.delivery_fulfilment.attempts) == 2
    attempt_1, attempt_2 = delivered.delivery_fulfilment.attempts
    assert attempt_1.attempt_number == 1
    assert attempt_1.driver_name == "Sean Gallagher"
    assert attempt_1.outcome == DeliveryAttemptOutcome.FAILED
    assert attempt_1.failure_reason == "No answer"
    assert attempt_1.dispatched_at == now
    assert attempt_1.completed_at == now + timedelta(minutes=30)
    assert attempt_2.attempt_number == 2
    assert attempt_2.driver_name == "Niamh Byrne"
    assert attempt_2.outcome == DeliveryAttemptOutcome.DELIVERED
    assert attempt_2.dispatched_at == now + timedelta(minutes=60)
    assert attempt_2.completed_at == now + timedelta(minutes=80)
    assert any(j.dedupe_key == f"order_delivered:{order_id}" for j in state.outbox_jobs)

    manifest_after = await svc.get_manifest(slot_id=state.orders[order_id].slot_id)
    assert manifest_after.items[0].attempt_count == 2

    # Further completion / dispatch rejected
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.dispatch_order(
            order_id,
            DeliveryDispatchRequest(driver_name="Late"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )


@pytest.mark.unit
async def test_dispatch_and_complete_guards_reject_collection_wrong_state_and_missing_row() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_delivery_order(state, status=OrderStatus.CONFIRMED)
    staff_id = uuid4()
    svc = _build_delivery_service(state)

    # Non-existent order
    with pytest.raises(NotFoundError):
        await svc.dispatch_order(
            uuid4(),
            DeliveryDispatchRequest(driver_name="Driver"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )

    # Dispatch before PACKED -> 409 InvalidOrderStateTransitionError
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.dispatch_order(
            order_id,
            DeliveryDispatchRequest(driver_name="Driver"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )

    # Collection order cannot be dispatched
    state.orders[order_id].status = OrderStatus.PACKED.value
    state.orders[order_id].fulfilment_type = FulfilmentType.COLLECTION.value
    with pytest.raises(ConflictError) as type_exc:
        await svc.dispatch_order(
            order_id,
            DeliveryDispatchRequest(driver_name="Driver"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert type_exc.value.code == "INVALID_FULFILMENT_TYPE"

    # Missing delivery_fulfilments row -> 409 DELIVERY_FULFILMENT_MISSING
    state.orders[order_id].fulfilment_type = FulfilmentType.DELIVERY.value
    del state.delivery_fulfilments[order_id]
    with pytest.raises(ConflictError) as missing_exc:
        await svc.dispatch_order(
            order_id,
            DeliveryDispatchRequest(driver_name="Driver"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert missing_exc.value.code == "DELIVERY_FULFILMENT_MISSING"
