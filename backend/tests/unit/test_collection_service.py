from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    ValidationDomainError,
)
from app.modules.collection.schemas import CollectionHandoverRequest, CollectionReadyRequest
from app.modules.collection.service import CollectionService
from app.modules.customers.models import CustomerProfileModel
from app.modules.orders.models import (
    CollectionFulfilmentModel,
    CollectionFulfilmentStatus,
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


class _MemoryCollectionRepo(_MemoryOrdersRepo):
    async def get_collection_fulfilment_by_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> CollectionFulfilmentModel | None:
        if for_update:
            self._state.lock_trace.append("lock_collection_fulfilment")
        return self._state.collection_fulfilments.get(order_id)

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
        normalized_code = pickup_code.strip().upper() if pickup_code else None
        rows: list[
            tuple[
                OrderModel,
                CollectionFulfilmentModel,
                FulfilmentSlotModel,
                CustomerProfileModel | None,
            ]
        ] = []
        for order in self._state.orders.values():
            if order.fulfilment_type != FulfilmentType.COLLECTION.value:
                continue
            if order_status is not None:
                if order.status != order_status:
                    continue
            elif order.status in (OrderStatus.PENDING_PAYMENT.value, OrderStatus.CANCELLED.value):
                continue
            if slot_id is not None and order.slot_id != slot_id:
                continue
            collection = self._state.collection_fulfilments.get(order.id)
            slot = self._state.slots.get(order.slot_id)
            if collection is None or slot is None:
                continue
            if collection_status is not None and collection.status != collection_status:
                continue
            if normalized_code is not None and collection.pickup_code.upper() != normalized_code:
                continue
            profile = next(
                (p for p in self._state.profiles.values() if p.id == order.customer_id),
                None,
            )
            rows.append((order, collection, slot, profile))

        rows.sort(key=lambda entry: (entry[2].starts_at, entry[0].created_at, entry[0].id))
        return rows[offset : offset + limit], len(rows)


def _seed_packed_collection_order(
    state: _OrdersMemoryState,
    *,
    pickup_code: str = "K7M4P2",
    slot_id: UUID | None = None,
    status: OrderStatus = OrderStatus.PACKED,
    collection_status: CollectionFulfilmentStatus = CollectionFulfilmentStatus.STAGING,
) -> UUID:
    _, _, _, default_coll_slot_id, prod_a_id, prod_b_id = (
        (None, None, None, None, None, None) if state.products else _seed_checkout_world(state)
    )
    resolved_slot_id = slot_id or default_coll_slot_id or next(iter(state.slots.keys()))
    profile_id = next(iter(state.profiles.values())).id
    prod_iter = iter(state.products.keys())
    pa = prod_a_id or next(prod_iter)
    pb = prod_b_id or next(prod_iter)
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=resolved_slot_id,
        product_a_id=pa,
        product_b_id=pb,
    )
    state.orders[order_id].fulfilment_type = FulfilmentType.COLLECTION.value
    state.orders[order_id].status = status.value
    state.collection_fulfilments[order_id] = CollectionFulfilmentModel(
        id=uuid4(),
        order_id=order_id,
        pickup_code=pickup_code,
        staging_zone=None,
        status=collection_status.value,
    )
    return order_id


def _build_collection_service(state: _OrdersMemoryState) -> CollectionService:
    return CollectionService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryCollectionRepo(state),
        now_fn=lambda: state.now,
    )


@pytest.mark.unit
async def test_collection_queue_filters_by_slot_status_and_pickup_code() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    o1 = _seed_packed_collection_order(state, pickup_code="ABC234")
    slot_id = state.orders[o1].slot_id
    o2 = _seed_packed_collection_order(state, pickup_code="XYZ789", slot_id=slot_id)
    _cancelled = _seed_packed_collection_order(
        state, pickup_code="CAN999", slot_id=slot_id, status=OrderStatus.CANCELLED
    )
    svc = _build_collection_service(state)

    queue = await svc.list_collections(slot_id=slot_id)
    assert queue.total == 2
    assert {item.order_id for item in queue.items} == {o1, o2}
    assert queue.items[0].customer_name is not None

    filtered = await svc.list_collections(pickup_code="xyz789")
    assert filtered.total == 1
    assert filtered.items[0].order_id == o2
    assert "pickup_code" not in filtered.items[0].model_dump()


@pytest.mark.unit
async def test_collection_ready_and_collect_handover_verify_pickup_code_and_emit_outbox() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_collection_order(state, pickup_code="K7M4P2")
    staff_id = uuid4()
    svc = _build_collection_service(state)

    # 1. PACKED -> READY_FOR_COLLECTION with staging_zone
    ready = await svc.mark_ready(
        order_id,
        CollectionReadyRequest(staging_zone="Chiller A", note="2 crates"),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert ready.status == OrderStatus.READY_FOR_COLLECTION
    assert ready.version == 3
    assert ready.collection_fulfilment is not None
    assert ready.collection_fulfilment.status == CollectionFulfilmentStatus.READY
    assert ready.collection_fulfilment.staging_zone == "Chiller A"
    assert ready.collection_fulfilment.ready_at == now
    assert any(j.dedupe_key == f"order_ready_for_collection:{order_id}" for j in state.outbox_jobs)

    # 2. Wrong pickup_code rejected cleanly without transitioning state
    with pytest.raises(ValidationDomainError) as bad_code:
        await svc.collect_order(
            order_id,
            CollectionHandoverRequest(pickup_code="WRONG1"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert bad_code.value.code == "INVALID_PICKUP_CODE"
    assert state.orders[order_id].status == OrderStatus.READY_FOR_COLLECTION.value

    # 3. Valid pickup_code (case-insensitive normalized) transitions to COLLECTED
    state.now = now + timedelta(minutes=25)
    collected = await svc.collect_order(
        order_id,
        CollectionHandoverRequest(pickup_code="k7m4p2"),
        actor_user_id=staff_id,
        actor_role="PICKER_STAFF",
    )
    assert collected.status == OrderStatus.COLLECTED
    assert collected.version == 4
    assert collected.collection_fulfilment is not None
    assert collected.collection_fulfilment.status == CollectionFulfilmentStatus.COLLECTED
    assert collected.collection_fulfilment.collected_at == state.now
    assert collected.collection_fulfilment.verified_by_user_id == staff_id
    assert any(j.dedupe_key == f"order_collected:{order_id}" for j in state.outbox_jobs)

    # 4. Duplicate handover rejected
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.collect_order(
            order_id,
            CollectionHandoverRequest(pickup_code="K7M4P2"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )


@pytest.mark.unit
async def test_collection_guards_reject_delivery_wrong_state_and_missing_record() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_collection_order(state, status=OrderStatus.PICKING)
    staff_id = uuid4()
    svc = _build_collection_service(state)

    with pytest.raises(NotFoundError):
        await svc.mark_ready(
            uuid4(),
            CollectionReadyRequest(staging_zone="Ambient 1"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )

    # Cannot mark ready from PICKING
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.mark_ready(
            order_id,
            CollectionReadyRequest(staging_zone="Ambient 1"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )

    # DELIVERY order rejected
    state.orders[order_id].status = OrderStatus.PACKED.value
    state.orders[order_id].fulfilment_type = FulfilmentType.DELIVERY.value
    with pytest.raises(ConflictError) as type_exc:
        await svc.mark_ready(
            order_id,
            CollectionReadyRequest(staging_zone="Ambient 1"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert type_exc.value.code == "INVALID_FULFILMENT_TYPE"

    # Missing collection_fulfilments row rejected
    state.orders[order_id].fulfilment_type = FulfilmentType.COLLECTION.value
    del state.collection_fulfilments[order_id]
    with pytest.raises(ConflictError) as missing_exc:
        await svc.mark_ready(
            order_id,
            CollectionReadyRequest(staging_zone="Ambient 1"),
            actor_user_id=staff_id,
            actor_role="PICKER_STAFF",
        )
    assert missing_exc.value.code == "COLLECTION_FULFILMENT_MISSING"
