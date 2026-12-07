import asyncio
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.security import UserRole
from app.modules.catalogue.models import ProductModel
from app.modules.checkout.gateway import StripeRefundSnapshot
from app.modules.inventory.models import InventoryItemModel, InventoryMovementReason
from app.modules.orders.models import (
    OrderItemModel,
    OrderStatus,
    PickStatus,
    SubstitutionRecordModel,
)
from app.modules.payments.models import PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.service import PaymentLifecycleService
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestItemModel,
    RefundRequestModel,
    RefundRequestStatus,
    ReturnItemModel,
    ReturnMethod,
    ReturnRequestModel,
    ReturnStatus,
)
from app.modules.returns_refunds.schemas import (
    AdminReturnCreateRequest,
    RefundRequestApproveRequest,
    RefundRequestCreateRequest,
    RefundRequestDecisionRequest,
    RefundRequestItemInput,
    RefundRequestReviewRequest,
    ReturnCreateRequest,
    ReturnDecisionRequest,
    ReturnInspectItemInput,
    ReturnInspectRequest,
    ReturnItemCreateInput,
    ReturnReceiveItemInput,
    ReturnReceiveRequest,
)
from app.modules.returns_refunds.service import ReturnsRefundsService

from tests.unit.test_admin_refund_service import _RefundTestGateway, _seed_captured_order
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
)


class _ReturnsMemoryState(_OrdersMemoryState):
    def __init__(self, now: datetime) -> None:
        super().__init__(now)
        self.refund_requests: dict[UUID, RefundRequestModel] = {}
        self.refund_request_items: list[RefundRequestItemModel] = []
        self.return_requests: dict[UUID, ReturnRequestModel] = {}
        self.return_items: list[ReturnItemModel] = []


class _ReturnsSnapshotUoW(_OrdersSnapshotUoW):
    def __init__(self, state: _ReturnsMemoryState) -> None:
        super().__init__(state)
        self._rstate = state
        self._rr_snap = deepcopy(state.refund_requests)
        self._rri_snap = deepcopy(state.refund_request_items)
        self._ret_snap = deepcopy(state.return_requests)
        self._reti_snap = deepcopy(state.return_items)

    async def __aenter__(self) -> "_ReturnsSnapshotUoW":
        return self

    async def rollback(self) -> None:
        await super().rollback()
        self._rstate.refund_requests = self._rr_snap
        self._rstate.refund_request_items = self._rri_snap
        self._rstate.return_requests = self._ret_snap
        self._rstate.return_items = self._reti_snap


class _MemoryReturnsRefundsRepo(_MemoryOrdersRepo):
    def __init__(self, state: _ReturnsMemoryState) -> None:
        super().__init__(state)
        self._rstate = state

    async def get_product_by_id(self, product_id: UUID) -> ProductModel | None:
        return self._rstate.products.get(product_id)

    async def sync_refund_request_on_refund_succeeded(
        self,
        *,
        refund_id: UUID,
        now: datetime,
    ) -> UUID | None:
        req = await self.get_refund_request_by_refund_id(refund_id, for_update=True)
        if req is not None and req.status == RefundRequestStatus.APPROVED.value:
            req.status = RefundRequestStatus.REFUNDED.value
            req.version += 1
            req.updated_at = now
            return req.id
        return None

    async def lock_inventory_items_ordered(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, InventoryItemModel]:
        return {
            pid: self._rstate.inventory[pid]
            for pid in sorted(set(product_ids))
            if pid in self._rstate.inventory
        }

    async def add_refund_request(self, req: RefundRequestModel) -> RefundRequestModel:
        self._rstate.refund_requests[req.id] = req
        return req

    async def add_refund_request_items(self, items: Sequence[RefundRequestItemModel]) -> None:
        self._rstate.refund_request_items.extend(items)

    async def get_refund_request_by_id(
        self, request_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None:
        _ = for_update
        return self._rstate.refund_requests.get(request_id)

    async def get_refund_request_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None:
        _ = for_update
        for req in self._rstate.refund_requests.values():
            if req.refund_id == refund_id:
                return req
        return None

    async def list_refund_request_items(
        self, refund_request_id: UUID
    ) -> list[RefundRequestItemModel]:
        return [
            item
            for item in self._rstate.refund_request_items
            if item.refund_request_id == refund_request_id
        ]

    async def list_refund_request_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[RefundRequestModel, RefundRequestItemModel]]:
        _ = for_update
        out: list[tuple[RefundRequestModel, RefundRequestItemModel]] = []
        for item in self._rstate.refund_request_items:
            req = self._rstate.refund_requests.get(item.refund_request_id)
            if req is not None and req.order_id == order_id:
                out.append((req, item))
        return out

    async def list_refund_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        requires_return: bool | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[RefundRequestModel], int]:
        rows = list(self._rstate.refund_requests.values())
        if order_id is not None:
            rows = [r for r in rows if r.order_id == order_id]
        if customer_id is not None:
            rows = [r for r in rows if r.customer_id == customer_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        if requires_return is not None:
            rows = [r for r in rows if r.requires_return is requires_return]
        if q:
            needle = q.strip().lower()
            rows = [
                r
                for r in rows
                if needle in r.request_number.lower()
                or needle in r.reason.lower()
                or (
                    (ord_row := self._rstate.orders.get(r.order_id)) is not None
                    and needle in ord_row.order_number.lower()
                )
            ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def add_return_request(self, ret: ReturnRequestModel) -> ReturnRequestModel:
        self._rstate.return_requests[ret.id] = ret
        return ret

    async def add_return_items(self, items: Sequence[ReturnItemModel]) -> None:
        self._rstate.return_items.extend(items)

    async def get_return_request_by_id(
        self, return_id: UUID, *, for_update: bool = False
    ) -> ReturnRequestModel | None:
        _ = for_update
        return self._rstate.return_requests.get(return_id)

    async def list_return_items(
        self, return_id: UUID, *, for_update: bool = False
    ) -> list[ReturnItemModel]:
        _ = for_update
        return [item for item in self._rstate.return_items if item.return_id == return_id]

    async def list_returns_for_refund_request(
        self, refund_request_id: UUID, *, for_update: bool = False
    ) -> list[ReturnRequestModel]:
        _ = for_update
        return [
            r
            for r in self._rstate.return_requests.values()
            if r.refund_request_id == refund_request_id
        ]

    async def list_return_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReturnRequestModel], int]:
        rows = list(self._rstate.return_requests.values())
        if order_id is not None:
            rows = [r for r in rows if r.order_id == order_id]
        if customer_id is not None:
            rows = [r for r in rows if r.customer_id == customer_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        if q:
            needle = q.strip().lower()
            rows = [
                r
                for r in rows
                if needle in r.return_number.lower()
                or needle in r.reason.lower()
                or (
                    (ord_row := self._rstate.orders.get(r.order_id)) is not None
                    and needle in ord_row.order_number.lower()
                )
            ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def list_return_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[ReturnRequestModel, ReturnItemModel]]:
        _ = for_update
        out: list[tuple[ReturnRequestModel, ReturnItemModel]] = []
        for item in self._rstate.return_items:
            parent = self._rstate.return_requests.get(item.return_id)
            if parent is not None and parent.order_id == order_id:
                out.append((parent, item))
        return out

    async def list_refunds_ledger(
        self,
        *,
        order_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[RefundModel, str, str]], int]:
        out: list[tuple[RefundModel, str, str]] = []
        for r in self._rstate.refunds:
            ord_row = self._rstate.orders[r.order_id]
            pmt_row = self._rstate.payments[r.order_id]
            if order_id is not None and r.order_id != order_id:
                continue
            if status is not None and r.status != status:
                continue
            if q:
                needle = q.strip().lower()
                if (
                    needle not in r.reason.lower()
                    and needle not in ord_row.order_number.lower()
                    and not (r.stripe_refund_id and needle in r.stripe_refund_id.lower())
                ):
                    continue
            out.append((r, ord_row.order_number, pmt_row.status))
        out.sort(key=lambda t: t[0].created_at, reverse=True)
        return out[offset : offset + limit], len(out)


def _seed_delivered_order(
    state: _ReturnsMemoryState,
    *,
    amount_captured: Decimal = Decimal("50.00"),
    order_status: OrderStatus = OrderStatus.DELIVERED,
) -> tuple[UUID, UUID, UUID, list[OrderItemModel]]:
    order_id, cust_user_id = _seed_captured_order(state, amount_captured=amount_captured)
    order = state.orders[order_id]
    order.status = order_status.value
    order_items = [item for item in state.order_items if item.order_id == order_id]
    return order_id, cust_user_id, order.customer_id, order_items


@pytest.mark.unit
async def test_refund_without_physical_return_happy_path_and_eligibility_guards() -> None:
    now = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, amount_captured=Decimal("40.00")
    )
    gateway = _RefundTestGateway()
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )

    # Pre-delivery CONFIRMED order is rejected
    state.orders[order_id].status = OrderStatus.CONFIRMED.value
    with pytest.raises(InvalidOrderStateTransitionError):
        await svc.create_customer_refund_request(
            user_id=cust_user_id,
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.MISSING_ITEM,
                reason="Missing item in bag",
                requested_amount=Decimal("5.00"),
            ),
        )
    state.orders[order_id].status = OrderStatus.DELIVERED.value

    # Other customer cannot see or submit (IDOR -> 404)
    with pytest.raises(NotFoundError):
        await svc.create_customer_refund_request(
            user_id=uuid4(),
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.MISSING_ITEM,
                reason="Missing item",
                requested_amount=Decimal("5.00"),
            ),
        )

    # Valid refund request without physical return (e.g. spoiled dairy)
    created = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
            reason="Cracked milk carton",
            requires_return=False,
            items=[
                RefundRequestItemInput(
                    order_item_id=order_items[0].id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("4.50"),
                    reason="Leaking lid",
                )
            ],
        ),
    )
    assert created.status == RefundRequestStatus.REQUESTED
    assert created.requires_return is False
    assert created.requested_amount == Decimal("4.50")

    manager_id = uuid4()
    reviewed = await svc.review_refund_request(
        request_id=created.id,
        payload=RefundRequestReviewRequest(resolution_note="Photo confirmed by manager"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert reviewed.status == RefundRequestStatus.UNDER_REVIEW

    before_on_hand = {pid: inv.on_hand_qty for pid, inv in state.inventory.items()}
    approved = await svc.approve_refund_request(
        request_id=created.id,
        payload=RefundRequestApproveRequest(
            approved_amount=Decimal("4.50"),
            resolution_note="Goodwill refund approved without physical return",
        ),
        idempotency_key="rr-approve-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert approved.status == RefundRequestStatus.REFUNDED
    assert approved.approved_amount == Decimal("4.50")
    assert approved.refund is not None
    assert approved.refund.status == RefundStatus.SUCCEEDED
    assert state.payments[order_id].amount_refunded == Decimal("4.50")
    assert state.payments[order_id].status == PaymentStatus.PARTIALLY_REFUNDED.value
    # No inventory movement occurred
    assert {pid: inv.on_hand_qty for pid, inv in state.inventory.items()} == before_on_hand
    assert len(state.return_requests) == 0

    # Idempotent replay does NOT call Stripe again
    calls_before = gateway.refund_calls
    replay = await svc.approve_refund_request(
        request_id=created.id,
        payload=RefundRequestApproveRequest(
            approved_amount=Decimal("4.50"),
            resolution_note="Goodwill refund approved without physical return",
        ),
        idempotency_key="rr-approve-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert replay.refund is not None
    assert replay.refund.id == approved.refund.id
    assert gateway.refund_calls == calls_before

    # Mismatched payload on same Idempotency-Key -> IdempotencyConflictError
    with pytest.raises(IdempotencyConflictError):
        await svc.approve_refund_request(
            request_id=created.id,
            payload=RefundRequestApproveRequest(approved_amount=Decimal("4.00")),
            idempotency_key="rr-approve-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )


@pytest.mark.unit
async def test_physical_return_inspection_restocks_only_restockable_and_partial_returns() -> None:
    now = datetime(2026, 12, 7, 14, 15, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, order_status=OrderStatus.COLLECTED
    )
    # Give item 0 ordered_qty=4, picked_qty=3, item 1 substituted
    item0 = order_items[0]
    item0.ordered_qty = Decimal("4.000")
    item0.picked_qty = Decimal("3.000")
    item1 = order_items[1]
    sub_product_id = uuid4()
    from copy import copy

    sub_prod = copy(state.products[item0.product_id])
    sub_prod.id = sub_product_id
    sub_prod.sku = "SUB-SKU-99"
    sub_prod.name = "Substitute Item"
    state.products[sub_product_id] = sub_prod
    from app.modules.inventory.models import InventoryItemModel

    state.inventory[sub_product_id] = InventoryItemModel(
        product_id=sub_product_id,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("2.000"),
        version=1,
        updated_at=now,
    )
    item1.pick_status = PickStatus.SUBSTITUTED.value
    item1.ordered_qty = Decimal("2.000")
    item1.picked_qty = Decimal("2.000")
    state.substitutions.append(
        SubstitutionRecordModel(
            id=uuid4(),
            order_item_id=item1.id,
            original_product_id=item1.product_id,
            substitute_product_id=sub_product_id,
            substitute_name_snapshot="Substitute Item",
            original_unit_price=Decimal("4.00"),
            substitute_unit_price=Decimal("3.00"),
            refund_delta_eur=Decimal("2.00"),
            picker_user_id=uuid4(),
            created_at=now,
        )
    )

    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=_RefundTestGateway(),
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )
    manager_id = uuid4()

    # Over-fulfilled request (> 3 picked) rejected
    with pytest.raises(ValidationDomainError) as over_req:
        await svc.create_customer_return(
            user_id=cust_user_id,
            order_id=order_id,
            payload=ReturnCreateRequest(
                return_method=ReturnMethod.IN_STORE_DROP_OFF,
                reason="Too many",
                items=[ReturnItemCreateInput(order_item_id=item0.id, requested_qty=Decimal("4"))],
            ),
        )
    assert over_req.value.code == "EXCEEDS_RETURNABLE_QTY"

    # Request returning 3 of item0 and 1 of substituted item1
    ret = await svc.create_customer_return(
        user_id=cust_user_id,
        order_id=order_id,
        payload=ReturnCreateRequest(
            return_method=ReturnMethod.IN_STORE_DROP_OFF,
            reason="Ordered surplus",
            items=[
                ReturnItemCreateInput(order_item_id=item0.id, requested_qty=Decimal("3")),
                ReturnItemCreateInput(order_item_id=item1.id, requested_qty=Decimal("1")),
            ],
        ),
    )
    assert ret.status == ReturnStatus.REQUESTED
    assert ret.items[1].product_id == sub_product_id

    auth_ret = await svc.authorize_return(
        return_id=ret.id,
        payload=ReturnDecisionRequest(note="Bring to customer service desk"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert auth_ret.status == ReturnStatus.AUTHORIZED

    # Inventory untouched prior to inspection
    inv0_before = state.inventory[item0.product_id].on_hand_qty
    inv_sub_before = state.inventory[sub_product_id].on_hand_qty

    # Customer hands in partial return: 2 of 3 for item0, 1 of 1 for substituted item1
    rec_ret = await svc.receive_return(
        return_id=ret.id,
        payload=ReturnReceiveRequest(
            items=[
                ReturnReceiveItemInput(return_item_id=ret.items[0].id, received_qty=Decimal("2")),
                ReturnReceiveItemInput(return_item_id=ret.items[1].id, received_qty=Decimal("1")),
            ],
            notes="2 units dropped off",
        ),
        idempotency_key="ret-rec-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert rec_ret.status == ReturnStatus.RECEIVED
    assert state.inventory[item0.product_id].on_hand_qty == inv0_before
    assert state.inventory[sub_product_id].on_hand_qty == inv_sub_before

    # Inspect: item0 -> 1 restockable, 1 damaged, 0 disposed; sub item1 -> 1 restockable
    insp_ret = await svc.inspect_return(
        return_id=ret.id,
        payload=ReturnInspectRequest(
            items=[
                ReturnInspectItemInput(
                    return_item_id=ret.items[0].id,
                    restockable_qty=Decimal("1"),
                    damaged_qty=Decimal("1"),
                    disposed_qty=Decimal("0"),
                    inspection_note="1 sealed, 1 dented",
                ),
                ReturnInspectItemInput(
                    return_item_id=ret.items[1].id,
                    restockable_qty=Decimal("1"),
                    damaged_qty=Decimal("0"),
                    disposed_qty=Decimal("0"),
                ),
            ],
            inspection_notes="Inspected at desk",
        ),
        idempotency_key="ret-insp-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert insp_ret.status == ReturnStatus.INSPECTED
    # Only restockable_qty increases inventory! Damaged does NOT!
    assert state.inventory[item0.product_id].on_hand_qty == inv0_before + Decimal("1.000")
    assert state.inventory[sub_product_id].on_hand_qty == inv_sub_before + Decimal("1.000")
    restock_moves = [
        m
        for m in state.inventory_movements
        if m.reason == InventoryMovementReason.RETURN_RESTOCK.value
    ]
    assert len(restock_moves) == 2
    assert all(m.reference_id == ret.id for m in restock_moves)

    # Idempotent inspect replay does NOT double-restock
    await svc.inspect_return(
        return_id=ret.id,
        payload=ReturnInspectRequest(
            items=[
                ReturnInspectItemInput(
                    return_item_id=ret.items[0].id,
                    restockable_qty=Decimal("1"),
                    damaged_qty=Decimal("1"),
                    disposed_qty=Decimal("0"),
                    inspection_note="1 sealed, 1 dented",
                ),
                ReturnInspectItemInput(
                    return_item_id=ret.items[1].id,
                    restockable_qty=Decimal("1"),
                    damaged_qty=Decimal("0"),
                    disposed_qty=Decimal("0"),
                ),
            ],
            inspection_notes="Inspected at desk",
        ),
        idempotency_key="ret-insp-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert state.inventory[item0.product_id].on_hand_qty == inv0_before + Decimal("1.000")

    # Remaining 1 unit of item0 (3 picked - 2 received = 1) can still be returned; 2 units rejected
    with pytest.raises(ValidationDomainError):
        await svc.create_admin_return(
            order_id=order_id,
            payload=AdminReturnCreateRequest(
                return_method=ReturnMethod.IN_STORE_DROP_OFF,
                reason="Walk-in remainder",
                receive_immediately=True,
                items=[ReturnItemCreateInput(order_item_id=item0.id, requested_qty=Decimal("2"))],
            ),
            actor_user_id=manager_id,
            actor_role=UserRole.ADMIN.value,
        )
    walkin = await svc.create_admin_return(
        order_id=order_id,
        payload=AdminReturnCreateRequest(
            return_method=ReturnMethod.IN_STORE_DROP_OFF,
            reason="Walk-in final unit",
            receive_immediately=True,
            items=[ReturnItemCreateInput(order_item_id=item0.id, requested_qty=Decimal("1"))],
        ),
        actor_user_id=manager_id,
        actor_role=UserRole.ADMIN.value,
    )
    assert walkin.status == ReturnStatus.RECEIVED


@pytest.mark.unit
async def test_requires_return_guard_cancellation_rejection_and_concurrent_balance_cap() -> None:
    now = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, amount_captured=Decimal("30.00")
    )
    gateway = _RefundTestGateway()
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )
    manager_id = uuid4()

    # 1. Refund request requiring physical return cannot be approved until return RECEIVED/INSPECTED
    req = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.CHANGED_MIND,
            reason="Unopened tea packs",
            requires_return=True,
            requested_amount=Decimal("20.00"),
        ),
    )
    with pytest.raises(ConflictError) as need_ret:
        await svc.approve_refund_request(
            request_id=req.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="need-ret-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )
    assert need_ret.value.code == "RETURN_REQUIRED_BEFORE_REFUND"

    ret = await svc.create_customer_return(
        user_id=cust_user_id,
        order_id=order_id,
        payload=ReturnCreateRequest(
            return_method=ReturnMethod.IN_STORE_DROP_OFF,
            reason="Returning unopened packs",
            refund_request_id=req.id,
            items=[
                ReturnItemCreateInput(order_item_id=order_items[0].id, requested_qty=Decimal("1"))
            ],
        ),
    )
    await svc.authorize_return(
        return_id=ret.id,
        payload=ReturnDecisionRequest(note="Approved"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    # Still AUTHORIZED (not yet RECEIVED) -> still blocked
    with pytest.raises(ConflictError):
        await svc.approve_refund_request(
            request_id=req.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="need-ret-2",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )
    await svc.receive_return(
        return_id=ret.id,
        payload=ReturnReceiveRequest(
            items=[
                ReturnReceiveItemInput(return_item_id=ret.items[0].id, received_qty=Decimal("1"))
            ]
        ),
        idempotency_key="rec-for-req",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )

    # 2. Create two requests competing for remaining 30.00 EUR (20.00 + 20.00)
    req2 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.LATE_DELIVERY,
            reason="Late courier fee refund",
            requires_return=False,
            requested_amount=Decimal("20.00"),
        ),
    )
    results = await asyncio.gather(
        svc.approve_refund_request(
            request_id=req.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="race-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        ),
        svc.approve_refund_request(
            request_id=req2.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="race-2",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        ),
        return_exceptions=True,
    )
    ok = [r for r in results if not isinstance(r, BaseException)]
    errs = [r for r in results if isinstance(r, BaseException)]
    assert len(ok) == 1
    assert len(errs) == 1
    assert isinstance(errs[0], ValidationDomainError)
    assert errs[0].code == "REFUND_EXCEEDS_CAPTURED_AMOUNT"

    # 3. Rejection & Cancellation consume zero balance
    req3 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.OTHER,
            reason="Cancel me",
            requested_amount=Decimal("5.00"),
        ),
    )
    cancelled = await svc.cancel_customer_refund_request(
        user_id=cust_user_id,
        request_id=req3.id,
        payload=RefundRequestDecisionRequest(resolution_note="Never mind"),
    )
    assert cancelled.status == RefundRequestStatus.CANCELLED

    req4 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.OTHER,
            reason="Reject me",
            requested_amount=Decimal("5.00"),
        ),
    )
    rejected = await svc.reject_refund_request(
        request_id=req4.id,
        payload=RefundRequestDecisionRequest(resolution_note="Outside return policy"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert rejected.status == RefundRequestStatus.REJECTED


@pytest.mark.unit
async def test_stripe_timeout_rejection_retry_and_webhook_reconciliation_convergence() -> None:
    now = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, _ = _seed_delivered_order(state, amount_captured=Decimal("25.00"))
    gateway = _RefundTestGateway()
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )
    manager_id = uuid4()

    # Scenario A: Stripe terminal rejection -> 422 REFUND_REJECTED; manager can retry later
    req_rej = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.QUALITY_ISSUE,
            reason="Sour milk",
            requested_amount=Decimal("6.00"),
        ),
    )
    gateway.reject_refund = True
    with pytest.raises(PaymentRejectedError):
        await svc.approve_refund_request(
            request_id=req_rej.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="rej-key-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )
    gateway.reject_refund = False
    assert state.refund_requests[req_rej.id].status == RefundRequestStatus.APPROVED
    assert state.payments[order_id].amount_refunded == Decimal("0.00")

    retried = await svc.retry_refund_request_payout(
        request_id=req_rej.id,
        idempotency_key="retry-rej-key-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert retried.status == RefundRequestStatus.REFUNDED
    assert state.payments[order_id].amount_refunded == Decimal("6.00")

    # Scenario B: Stripe timeout (503) -> replay/recover_stale_payments converges cleanly
    req_uncertain = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
            reason="Crushed box",
            requested_amount=Decimal("9.00"),
        ),
    )
    gateway.refund_uncertain = True
    with pytest.raises(ExternalServiceUnavailableError) as unc:
        await svc.approve_refund_request(
            request_id=req_uncertain.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="uncertain-key-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )
    assert unc.value.code == "REFUND_STATUS_UNCERTAIN"
    gateway.refund_uncertain = False
    assert state.refund_requests[req_uncertain.id].status == RefundRequestStatus.APPROVED
    assert state.refund_requests[req_uncertain.id].approval_idempotency_key == "uncertain-key-1"

    # Simulate Stripe async success & PaymentLifecycleService pending refund reconciliation
    pending_refund = next(
        r for r in state.refunds if r.id == state.refund_requests[req_uncertain.id].refund_id
    )
    snap = StripeRefundSnapshot(
        stripe_refund_id="re_recovered_9",
        payment_intent_id=state.payments[order_id].stripe_payment_intent_id,
        amount_cents=900,
        currency="EUR",
        status="succeeded",
    )
    gateway.refunds["re_recovered_9"] = snap
    gateway.refunds_by_idempotency_key[f"refund_{pending_refund.id}"] = snap
    lifecycle = PaymentLifecycleService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        gateway=gateway,
        webhook_secret="whsec_unit",
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now + timedelta(minutes=3),
    )
    rec_summary = await lifecycle.recover_stale_payments()
    assert rec_summary.reconciled_pending_refunds == 1
    assert state.refund_requests[req_uncertain.id].status == RefundRequestStatus.REFUNDED
    assert state.payments[order_id].amount_refunded == Decimal("15.00")

    # Replaying original Idempotency-Key after async recovery returns REFUNDED cleanly
    calls_before = gateway.refund_calls
    settled_replay = await svc.approve_refund_request(
        request_id=req_uncertain.id,
        payload=RefundRequestApproveRequest(),
        idempotency_key="uncertain-key-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert settled_replay.status == RefundRequestStatus.REFUNDED
    assert gateway.refund_calls == calls_before


@pytest.mark.unit
async def test_cumulative_item_level_refund_cap_across_claims_and_approvals() -> None:
    now = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, amount_captured=Decimal("20.00")
    )
    # Override both lines to 10.00 each (20.00 total) so payment balance cannot mask item cap.
    item_a, item_b = order_items[0], order_items[1]
    item_a.unit_price_incl_vat = Decimal("5.00")
    item_a.line_total = Decimal("10.00")
    item_b.unit_price_incl_vat = Decimal("5.00")
    item_b.line_total = Decimal("10.00")

    gateway = _RefundTestGateway()
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )
    manager_id = uuid4()

    # Claim 1 claims 6.00 EUR on item A (cap 10.00)
    req1 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
            reason="Partial damage item A",
            items=[
                RefundRequestItemInput(
                    order_item_id=item_a.id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("6.00"),
                )
            ],
        ),
    )

    # Claim 2 (5.00 on item A) exceeds cumulative 10.00 item cap despite 20.00 payment balance.
    with pytest.raises(ValidationDomainError) as over_item:
        await svc.create_customer_refund_request(
            user_id=cust_user_id,
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
                reason="Over-claiming item A",
                items=[
                    RefundRequestItemInput(
                        order_item_id=item_a.id,
                        requested_qty=Decimal("1"),
                        requested_amount=Decimal("5.00"),
                    )
                ],
            ),
        )
    assert over_item.value.code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

    # Claim 2 for exact remaining 4.00 EUR on item A succeeds (6.00 + 4.00 = 10.00)
    req2 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.QUALITY_ISSUE,
            reason="Remaining item A issue",
            items=[
                RefundRequestItemInput(
                    order_item_id=item_a.id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("4.00"),
                )
            ],
        ),
    )

    # Manager overrides Claim 1 approval upwards to 8.00 EUR (still <= 10.00 cap on item A)
    approved_req1 = await svc.approve_refund_request(
        request_id=req1.id,
        payload=RefundRequestApproveRequest(approved_amount=Decimal("8.00")),
        idempotency_key="item-cap-app-1",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert approved_req1.status == RefundRequestStatus.REFUNDED
    assert approved_req1.items[0].approved_amount == Decimal("8.00")

    # Now approving Claim 2 (4.00 EUR on item A) must be blocked at approval (8.00 + 4.00 > 10.00)
    with pytest.raises(ValidationDomainError) as over_app:
        await svc.approve_refund_request(
            request_id=req2.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="item-cap-app-2",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        )
    assert over_app.value.code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

    # Rejecting Claim 2 frees pending claim capacity so remaining 2.00 A + 10.00 B succeeds.
    await svc.reject_refund_request(
        request_id=req2.id,
        payload=RefundRequestDecisionRequest(resolution_note="Use remaining cap"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    req3 = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
            reason="Remaining A plus full B",
            items=[
                RefundRequestItemInput(
                    order_item_id=item_a.id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("2.00"),
                ),
                RefundRequestItemInput(
                    order_item_id=item_b.id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("10.00"),
                ),
            ],
        ),
    )
    approved_req3 = await svc.approve_refund_request(
        request_id=req3.id,
        payload=RefundRequestApproveRequest(),
        idempotency_key="item-cap-app-3",
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert approved_req3.status == RefundRequestStatus.REFUNDED


@pytest.mark.unit
async def test_concurrent_item_level_claims_and_approvals_preserve_item_cap() -> None:
    now = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, amount_captured=Decimal("20.00")
    )
    item_a, item_b = order_items[0], order_items[1]
    item_a.unit_price_incl_vat = Decimal("5.00")
    item_a.line_total = Decimal("10.00")
    item_b.unit_price_incl_vat = Decimal("5.00")
    item_b.line_total = Decimal("10.00")

    gateway = _RefundTestGateway()
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: now,
    )
    manager_id = uuid4()

    # 1. Concurrent customer claims competing for item_a's 10.00 EUR cap (6.00 + 6.00 > 10.00)
    c1, c2 = await asyncio.gather(
        svc.create_customer_refund_request(
            user_id=cust_user_id,
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
                reason="Concurrent item A claim 1",
                items=[
                    RefundRequestItemInput(
                        order_item_id=item_a.id,
                        requested_qty=Decimal("1"),
                        requested_amount=Decimal("6.00"),
                    )
                ],
            ),
        ),
        svc.create_customer_refund_request(
            user_id=cust_user_id,
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.QUALITY_ISSUE,
                reason="Concurrent item A claim 2",
                items=[
                    RefundRequestItemInput(
                        order_item_id=item_a.id,
                        requested_qty=Decimal("1"),
                        requested_amount=Decimal("6.00"),
                    )
                ],
            ),
        ),
        return_exceptions=True,
    )
    c_wins = [r for r in (c1, c2) if not isinstance(r, BaseException)]
    c_losses = [r for r in (c1, c2) if isinstance(r, BaseException)]
    assert len(c_wins) == 1
    assert len(c_losses) == 1
    assert isinstance(c_losses[0], ValidationDomainError)
    assert c_losses[0].code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

    req_first = c_wins[0]
    assert not isinstance(req_first, BaseException)

    # Move req_first to UNDER_REVIEW and confirm cap still blocks over-claim
    reviewed = await svc.review_refund_request(
        request_id=req_first.id,
        payload=RefundRequestReviewRequest(resolution_note="Reviewing item A"),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER.value,
    )
    assert reviewed.status == RefundRequestStatus.UNDER_REVIEW
    with pytest.raises(ValidationDomainError) as under_rev_over:
        await svc.create_customer_refund_request(
            user_id=cust_user_id,
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.OTHER,
                reason="Overlaps UNDER_REVIEW request",
                items=[
                    RefundRequestItemInput(
                        order_item_id=item_a.id,
                        requested_qty=Decimal("1"),
                        requested_amount=Decimal("4.50"),
                    )
                ],
            ),
        )
    assert under_rev_over.value.code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

    # Valid second claim for remaining 4.00 EUR on item_a succeeds
    req_second = await svc.create_customer_refund_request(
        user_id=cust_user_id,
        order_id=order_id,
        payload=RefundRequestCreateRequest(
            reason_code=RefundReasonCode.OTHER,
            reason="Remaining 4.00 on item A",
            items=[
                RefundRequestItemInput(
                    order_item_id=item_a.id,
                    requested_qty=Decimal("1"),
                    requested_amount=Decimal("4.00"),
                )
            ],
        ),
    )

    # 2. Concurrent approvals on item_a: req_first (8.00) vs req_second (4.00) exceed 10.00 cap.
    a1, a2 = await asyncio.gather(
        svc.approve_refund_request(
            request_id=req_first.id,
            payload=RefundRequestApproveRequest(approved_amount=Decimal("8.00")),
            idempotency_key="conc-item-app-1",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        ),
        svc.approve_refund_request(
            request_id=req_second.id,
            payload=RefundRequestApproveRequest(),
            idempotency_key="conc-item-app-2",
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER.value,
        ),
        return_exceptions=True,
    )
    a_wins = [r for r in (a1, a2) if not isinstance(r, BaseException)]
    a_losses = [r for r in (a1, a2) if isinstance(r, BaseException)]
    assert len(a_wins) == 1
    assert len(a_losses) == 1
    assert isinstance(a_losses[0], ValidationDomainError)
    assert a_losses[0].code == "EXCEEDS_ITEM_REFUNDABLE_CAP"
