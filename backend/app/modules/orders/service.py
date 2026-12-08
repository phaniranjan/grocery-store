from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    InsufficientStockError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    PermissionDeniedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, calculate_line_drs_deposit, quantize_eur, to_stripe_cents
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import PricingUnit
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.customers.models import SubstitutionPreference
from app.modules.inventory.models import (
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    CollectionFulfilmentStatus,
    DeliveryAttemptOutcome,
    DeliveryFulfilmentStatus,
    OrderModel,
    OrderStatus,
    OrderStatusHistoryModel,
    PickStatus,
    StockReservationModel,
    StockReservationStatus,
    SubstitutionRecordModel,
)
from app.modules.orders.repository import OrdersRepository, SqlAlchemyOrdersRepository
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    CollectionFulfilmentSnapshotResponse,
    CustomerOrderCancelRequest,
    DeliveryAttemptResponse,
    DeliveryFulfilmentSnapshotResponse,
    OrderDetailResponse,
    OrderItemPickAction,
    OrderItemPickRequest,
    OrderItemResponse,
    OrderItemSubstituteRequest,
    OrderListResponse,
    OrderPaymentSummaryResponse,
    OrderRefundResponse,
    OrderSlotSummaryResponse,
    OrderStatusHistoryResponse,
    OrderSubstitutionResponse,
    OrderSummaryResponse,
)
from app.modules.orders.state_machine import (
    ADMIN_PATCH_ALLOWED_TRANSITIONS,
    ORDER_ALLOWED_TRANSITIONS,
    validate_order_transition,
)
from app.modules.payments.models import PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.transitions import (
    classify_stripe_refund_result,
    compute_committed_refunds,
    recompute_payment_refund_totals,
)
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_UNIT_SCALE = Decimal("1")
_REFUND_LEASE_TTL = timedelta(minutes=2)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class _PendingRefundTask:
    refund_id: UUID
    order_id: UUID
    order_number: str
    customer_id: UUID
    payment_intent_id: str
    amount_eur: Decimal
    reason: str
    email_event: str
    email_dedupe_key: str
    lease_token: str


class OrdersService:
    """Order FSM, customer order history/self-cancellation, and admin picking/substitutions."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        payment_gateway: StripeOperationsGateway,
        repo_factory: Callable[[AsyncSession], OrdersRepository] = SqlAlchemyOrdersRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._payment_gateway = payment_gateway
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def list_customer_orders(
        self,
        user_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> OrderListResponse:
        """List authenticated customer's own orders in reverse chronological order."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                return OrderListResponse(items=[], total=0, limit=limit, offset=offset)
            orders, total = await repo.list_orders(
                customer_id=profile.id,
                limit=limit,
                offset=offset,
            )
            return await self._build_order_list_response(
                repo, orders=orders, total=total, limit=limit, offset=offset
            )

    async def get_customer_order_detail(
        self,
        user_id: UUID,
        order_id: UUID,
    ) -> OrderDetailResponse:
        """Return full detail for one of the customer's own orders (IDOR-safe)."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            return await self._hydrate_order_detail(repo, order)

    async def cancel_customer_order(
        self,
        user_id: UUID,
        order_id: UUID,
        payload: CustomerOrderCancelRequest,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Customer self-cancellation when status is CONFIRMED and now < slot.cutoff_at."""
        now = self._now_fn()
        pending_refund: _PendingRefundTask | None = None
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            if order.status != OrderStatus.CONFIRMED.value:
                raise InvalidOrderStateTransitionError(
                    "Customers can only self-cancel CONFIRMED orders "
                    f"(current status: {order.status})."
                )
            validate_order_transition(
                order.status,
                OrderStatus.CANCELLED,
                allowed_map=ORDER_ALLOWED_TRANSITIONS,
            )

            slot = await repo.get_slot_by_id(order.slot_id, for_update=True)
            if slot is None:
                raise ConflictError(
                    "Order fulfilment slot record is missing; cannot verify cancellation cutoff.",
                    code="FULFILMENT_SLOT_MISSING",
                )
            if _ensure_utc(now) >= _ensure_utc(slot.cutoff_at):
                raise ConflictError(
                    "Cancellation cutoff time has passed for this fulfilment slot.",
                    code="CANCELLATION_CUTOFF_PASSED",
                )

            reason = payload.reason or "Cancelled by customer before cutoff."
            pending_refund = await self._cancel_order_in_tx(
                repo,
                order=order,
                slot=slot,
                now=now,
                actor_user_id=user_id,
                actor_role="CUSTOMER",
                refund_reason="CUSTOMER_SELF_CANCEL",
                audit_action="ORDER_CUSTOMER_SELF_CANCELLED",
                history_reason=reason,
                ip_address=ip_address,
                request_id=request_id,
            )
            await uow.commit()

        if pending_refund is not None:
            await self._execute_and_finalize_refund(
                pending_refund,
                actor_user_id=user_id,
                actor_role="CUSTOMER",
                ip_address=ip_address,
                request_id=request_id,
            )
        return await self._load_order_detail(order_id)

    async def list_admin_orders(
        self,
        *,
        status: OrderStatus | None = None,
        slot_id: UUID | None = None,
        fulfilment_type: FulfilmentType | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> OrderListResponse:
        """List orders for picking and store operations with optional filters."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            orders, total = await repo.list_orders(
                status=status.value if status is not None else None,
                slot_id=slot_id,
                fulfilment_type=fulfilment_type.value if fulfilment_type is not None else None,
                q=q,
                limit=limit,
                offset=offset,
            )
            return await self._build_order_list_response(
                repo, orders=orders, total=total, limit=limit, offset=offset
            )

    async def get_admin_order_detail(self, order_id: UUID) -> OrderDetailResponse:
        """Return full operational detail for any order."""
        return await self._load_order_detail(order_id)

    async def transition_order_status(
        self,
        order_id: UUID,
        payload: AdminOrderStatusTransitionRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Advance CONFIRMED -> PICKING, PICKING -> PACKED, or CONFIRMED|PICKING -> CANCELLED."""
        if payload.to_status == OrderStatus.CANCELLED and actor_role not in {
            UserRole.STORE_MANAGER.value,
            UserRole.ADMIN.value,
        }:
            raise PermissionDeniedError(
                "Store Manager or Admin role is required to cancel an order.",
                code="INSUFFICIENT_PERMISSIONS",
            )
        now = self._now_fn()
        pending_refund: _PendingRefundTask | None = None

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            previous_status = order.status
            target_status = validate_order_transition(
                previous_status,
                payload.to_status,
                allowed_map=ADMIN_PATCH_ALLOWED_TRANSITIONS,
            )

            if target_status == OrderStatus.PICKING:
                reason = payload.reason or "Picking started by store staff."
                order.status = OrderStatus.PICKING.value
                order.version = (order.version or 1) + 1
                order.updated_at = now
                await self._record_transition_logs(
                    repo,
                    order=order,
                    from_status=previous_status,
                    to_status=OrderStatus.PICKING.value,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    audit_action="ORDER_STATUS_TRANSITION",
                    history_reason=reason,
                    now=now,
                    ip_address=ip_address,
                    request_id=request_id,
                )
            elif target_status == OrderStatus.CANCELLED:
                slot = await repo.get_slot_by_id(order.slot_id, for_update=True)
                if slot is None:
                    raise ConflictError(
                        "Order fulfilment slot record is missing; cannot cancel safely.",
                        code="FULFILMENT_SLOT_MISSING",
                    )
                reason = payload.reason or "Cancelled by store operations."
                pending_refund = await self._cancel_order_in_tx(
                    repo,
                    order=order,
                    slot=slot,
                    now=now,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    refund_reason="STORE_CANCEL",
                    audit_action="ORDER_STORE_CANCELLED",
                    history_reason=reason,
                    ip_address=ip_address,
                    request_id=request_id,
                )
            else:
                # PICKING -> PACKED
                reason = payload.reason or "Order packed and reconciled."
                pending_refund = await self._pack_order_in_tx(
                    repo,
                    order=order,
                    now=now,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    history_reason=reason,
                    ip_address=ip_address,
                    request_id=request_id,
                )

            await uow.commit()

        if pending_refund is not None:
            await self._execute_and_finalize_refund(
                pending_refund,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
            )
        return await self._load_order_detail(order_id)

    async def pick_order_item(
        self,
        order_id: UUID,
        item_id: UUID,
        payload: OrderItemPickRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Mark an individual PENDING line item PICKED or OUT_OF_STOCK during PICKING."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.status != OrderStatus.PICKING.value:
                raise InvalidOrderStateTransitionError(
                    "Items can only be picked when order status is PICKING "
                    f"(current status: {order.status})."
                )

            item = await repo.get_order_item_by_id(order_id, item_id, for_update=True)
            if item is None:
                raise NotFoundError("Order item not found.", code="ORDER_ITEM_NOT_FOUND")
            if item.pick_status != PickStatus.PENDING.value:
                raise ConflictError(
                    f"Order item is already resolved with status {item.pick_status}.",
                    code="ORDER_ITEM_ALREADY_RESOLVED",
                )

            if payload.action == OrderItemPickAction.PICKED:
                ordered_qty = item.ordered_qty.quantize(_QTY_SCALE)
                picked_qty = (
                    ordered_qty if payload.picked_qty is None else payload.picked_qty
                ).quantize(_QTY_SCALE)
                if picked_qty <= _ZERO_QTY:
                    raise ValidationDomainError(
                        "picked_qty must be positive; use OUT_OF_STOCK when zero units remain.",
                        code="INVALID_PICK_QUANTITY",
                    )
                if picked_qty > ordered_qty:
                    raise ValidationDomainError(
                        "picked_qty cannot exceed ordered_qty.",
                        code="INVALID_PICK_QUANTITY",
                    )
                if (
                    item.pricing_unit == PricingUnit.UNIT.value
                    and picked_qty != picked_qty.quantize(_UNIT_SCALE)
                ):
                    raise ValidationDomainError(
                        "picked_qty must be a whole integer for unit-priced products.",
                        code="INVALID_PICK_QUANTITY",
                    )

                unpicked_qty = (ordered_qty - picked_qty).quantize(_QTY_SCALE)
                if unpicked_qty > _ZERO_QTY:
                    inventories = await repo.lock_inventory_items_ordered([item.product_id])
                    reservations = await repo.get_stock_reservations_for_order(
                        order.id, for_update=True
                    )
                    movements: list[InventoryMovementModel] = []
                    self._release_or_return_product_reservation(
                        product_id=item.product_id,
                        qty_to_return=unpicked_qty,
                        inventories=inventories,
                        reservations=reservations,
                        order=order,
                        actor_user_id=actor_user_id,
                        note=(
                            f"Short-picked {item.sku_snapshot} "
                            f"({picked_qty}/{ordered_qty}) for order {order.order_number}"
                        ),
                        now=now,
                        movements_out=movements,
                    )
                    await repo.add_inventory_movements(movements)

                item.pick_status = PickStatus.PICKED.value
                item.picked_qty = picked_qty
                item.actual_weight_grams = payload.actual_weight_grams
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        action="ORDER_ITEM_PICKED",
                        entity_type="order_item",
                        entity_id=item.id,
                        before_state={"pick_status": PickStatus.PENDING.value},
                        after_state={
                            "order_id": str(order.id),
                            "pick_status": PickStatus.PICKED.value,
                            "ordered_qty": str(ordered_qty),
                            "picked_qty": str(picked_qty),
                            "unpicked_returned_qty": str(unpicked_qty),
                            "actual_weight_grams": payload.actual_weight_grams,
                        },
                        ip_address=ip_address,
                        request_id=request_id,
                        created_at=now,
                    )
                )
            else:
                if (
                    payload.picked_qty is not None and payload.picked_qty > _ZERO_QTY
                ) or payload.actual_weight_grams is not None:
                    raise ValidationDomainError(
                        "Cannot provide non-zero picked_qty or actual_weight_grams "
                        "for OUT_OF_STOCK.",
                        code="INVALID_PICK_QUANTITY",
                    )

                inventories = await repo.lock_inventory_items_ordered([item.product_id])
                reservations = await repo.get_stock_reservations_for_order(
                    order.id, for_update=True
                )
                oos_movements: list[InventoryMovementModel] = []
                returned_qty = item.ordered_qty.quantize(_QTY_SCALE)
                self._release_or_return_product_reservation(
                    product_id=item.product_id,
                    qty_to_return=returned_qty,
                    inventories=inventories,
                    reservations=reservations,
                    order=order,
                    actor_user_id=actor_user_id,
                    note=(
                        f"Item {item.sku_snapshot} marked out of stock "
                        f"for order {order.order_number}"
                    ),
                    now=now,
                    movements_out=oos_movements,
                )
                await repo.add_inventory_movements(oos_movements)

                item.pick_status = PickStatus.OUT_OF_STOCK.value
                item.picked_qty = _ZERO_QTY
                item.actual_weight_grams = None
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        action="ORDER_ITEM_OUT_OF_STOCK",
                        entity_type="order_item",
                        entity_id=item.id,
                        before_state={"pick_status": PickStatus.PENDING.value},
                        after_state={
                            "order_id": str(order.id),
                            "pick_status": PickStatus.OUT_OF_STOCK.value,
                            "returned_qty": str(returned_qty),
                        },
                        ip_address=ip_address,
                        request_id=request_id,
                        created_at=now,
                    )
                )

            order.updated_at = now
            await uow.commit()

        return await self._load_order_detail(order_id)

    async def substitute_order_item(
        self,
        order_id: UUID,
        item_id: UUID,
        payload: OrderItemSubstituteRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Substitute a PENDING line, swap stock in sorted order, and log delta."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.status != OrderStatus.PICKING.value:
                raise InvalidOrderStateTransitionError(
                    "Items can only be substituted when order status is PICKING "
                    f"(current status: {order.status})."
                )

            item = await repo.get_order_item_by_id(order_id, item_id, for_update=True)
            if item is None:
                raise NotFoundError("Order item not found.", code="ORDER_ITEM_NOT_FOUND")
            if item.pick_status != PickStatus.PENDING.value:
                raise ConflictError(
                    f"Order item is already resolved with status {item.pick_status}.",
                    code="ORDER_ITEM_ALREADY_RESOLVED",
                )
            if item.substitution_pref != SubstitutionPreference.ALLOW_SIMILAR.value:
                raise ConflictError(
                    "Customer opted out of substitutions for this item.",
                    code="SUBSTITUTION_NOT_ALLOWED",
                )
            if payload.substitute_product_id == item.product_id:
                raise ValidationDomainError(
                    "Substitute product must differ from the original ordered product.",
                    code="SAME_PRODUCT_SUBSTITUTION",
                )

            sub_product = await repo.get_product_by_id(payload.substitute_product_id)
            if sub_product is None:
                raise NotFoundError(
                    "Substitute product was not found.",
                    code="SUBSTITUTE_PRODUCT_NOT_FOUND",
                )
            if not sub_product.is_active:
                raise ValidationDomainError(
                    "Substitute product is inactive.",
                    code="INACTIVE_PRODUCT",
                )

            ordered_qty = item.ordered_qty.quantize(_QTY_SCALE)
            sub_qty = (
                ordered_qty if payload.substitute_qty is None else payload.substitute_qty
            ).quantize(_QTY_SCALE)
            if sub_qty <= _ZERO_QTY:
                raise ValidationDomainError(
                    "substitute_qty must be greater than zero.",
                    code="INVALID_SUBSTITUTION_QUANTITY",
                )
            if sub_product.pricing_unit == PricingUnit.UNIT.value and sub_qty != sub_qty.quantize(
                _UNIT_SCALE
            ):
                raise ValidationDomainError(
                    "Cannot substitute a fractional weight quantity with a unit-priced product.",
                    code="INVALID_SUBSTITUTION_QUANTITY",
                )

            inventories = await repo.lock_inventory_items_ordered(
                sorted({item.product_id, sub_product.id})
            )
            sub_inv = inventories.get(sub_product.id)
            available = (
                max(_ZERO_QTY, sub_inv.on_hand_qty - sub_inv.reserved_qty).quantize(_QTY_SCALE)
                if sub_inv is not None
                else _ZERO_QTY
            )
            if sub_inv is None or available < sub_qty:
                raise InsufficientStockError(
                    "Substitute product does not have sufficient available stock.",
                    details=[
                        {
                            "product_id": str(sub_product.id),
                            "sku": sub_product.sku,
                            "requested_qty": str(sub_qty),
                            "available_qty": str(available),
                        }
                    ],
                )

            reservations = await repo.get_stock_reservations_for_order(order.id, for_update=True)
            movements: list[InventoryMovementModel] = []
            orig_res = self._release_or_return_product_reservation(
                product_id=item.product_id,
                qty_to_return=ordered_qty,
                inventories=inventories,
                reservations=reservations,
                order=order,
                actor_user_id=actor_user_id,
                note=f"Returned {item.sku_snapshot} for substitution on order {order.order_number}",
                now=now,
                movements_out=movements,
            )

            sub_inv.on_hand_qty = (sub_inv.on_hand_qty - sub_qty).quantize(_QTY_SCALE)
            sub_inv.version = (sub_inv.version or 0) + 1
            sub_inv.updated_at = now
            movements.append(
                InventoryMovementModel(
                    id=uuid4(),
                    product_id=sub_product.id,
                    delta_qty=-sub_qty,
                    reason=InventoryMovementReason.ORDER_COMMIT.value,
                    reference_id=order.id,
                    note=f"Committed substitute {sub_product.sku} for order {order.order_number}",
                    actor_user_id=actor_user_id,
                    created_at=now,
                )
            )
            await repo.add_inventory_movements(movements)

            existing_sub_res = next(
                (r for r in reservations if r.product_id == sub_product.id),
                None,
            )
            if existing_sub_res is not None:
                if existing_sub_res.status == StockReservationStatus.COMMITTED.value:
                    existing_sub_res.qty = (existing_sub_res.qty + sub_qty).quantize(_QTY_SCALE)
                else:
                    existing_sub_res.qty = sub_qty
                    existing_sub_res.status = StockReservationStatus.COMMITTED.value
            else:
                await repo.add_stock_reservations(
                    [
                        StockReservationModel(
                            id=uuid4(),
                            order_id=order.id,
                            product_id=sub_product.id,
                            qty=sub_qty,
                            status=StockReservationStatus.COMMITTED.value,
                            expires_at=orig_res.expires_at if orig_res is not None else now,
                            created_at=now,
                        )
                    ]
                )

            # Explicit accounting policy ("NET_PAID_VS_SUBSTITUTE_GROSS"):
            # Checkout promo discounts remain bound to the original checkout line snapshot
            # (item.line_total already deducts item.discount_allocated and includes DRS deposit).
            # The substitute is priced at its shelf gross + DRS for sub_qty, and the refund delta
            # is capped within [0.00, item.line_total] so refunds never exceed charged amounts.
            sub_merchandise_gross = quantize_eur(sub_product.unit_price_incl_vat * sub_qty)
            sub_deposit = calculate_line_drs_deposit(sub_product.deposit_amount_eur, sub_qty)
            sub_gross_for_qty = quantize_eur(sub_merchandise_gross + sub_deposit)
            original_net_paid = quantize_eur(item.line_total)
            refund_delta_eur = min(
                original_net_paid,
                max(ZERO_EUR, quantize_eur(original_net_paid - sub_gross_for_qty)),
            )
            retained_line_charge = quantize_eur(original_net_paid - refund_delta_eur)

            item.pick_status = PickStatus.SUBSTITUTED.value
            item.picked_qty = sub_qty
            item.actual_weight_grams = None

            sub_record = SubstitutionRecordModel(
                id=uuid4(),
                order_item_id=item.id,
                original_product_id=item.product_id,
                substitute_product_id=sub_product.id,
                substitute_name_snapshot=sub_product.name,
                original_unit_price=item.unit_price_incl_vat,
                substitute_unit_price=sub_product.unit_price_incl_vat,
                refund_delta_eur=refund_delta_eur,
                picker_user_id=actor_user_id,
                created_at=now,
            )
            await repo.add_substitution_record(sub_record)
            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="ORDER_ITEM_SUBSTITUTED",
                    entity_type="order_item",
                    entity_id=item.id,
                    before_state={
                        "pick_status": PickStatus.PENDING.value,
                        "product_id": str(item.product_id),
                        "ordered_qty": str(ordered_qty),
                        "unit_price_incl_vat": f"{item.unit_price_incl_vat:.2f}",
                        "original_discount_allocated_eur": f"{item.discount_allocated:.2f}",
                        "original_deposit_eur": f"{item.deposit_amount:.2f}",
                        "original_net_paid_eur": f"{original_net_paid:.2f}",
                    },
                    after_state={
                        "order_id": str(order.id),
                        "pick_status": PickStatus.SUBSTITUTED.value,
                        "pricing_policy": "NET_PAID_VS_SUBSTITUTE_GROSS",
                        "substitute_product_id": str(sub_product.id),
                        "substitute_qty": str(sub_qty),
                        "substitute_unit_price": f"{sub_product.unit_price_incl_vat:.2f}",
                        "substitute_merchandise_gross_eur": f"{sub_merchandise_gross:.2f}",
                        "substitute_deposit_eur": f"{sub_deposit:.2f}",
                        "substitute_gross_total_eur": f"{sub_gross_for_qty:.2f}",
                        "refund_delta_eur": f"{refund_delta_eur:.2f}",
                        "retained_line_charge_eur": f"{retained_line_charge:.2f}",
                        "reason": payload.reason,
                    },
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            order.updated_at = now
            await uow.commit()

        return await self._load_order_detail(order_id)

    def _release_or_return_product_reservation(
        self,
        *,
        product_id: UUID,
        qty_to_return: Decimal,
        inventories: dict[UUID, InventoryItemModel],
        reservations: list[StockReservationModel],
        order: OrderModel,
        actor_user_id: UUID,
        note: str,
        now: datetime,
        movements_out: list[InventoryMovementModel],
    ) -> StockReservationModel | None:
        res = next((r for r in reservations if r.product_id == product_id), None)
        if res is None or res.status != StockReservationStatus.COMMITTED.value:
            raise ConflictError(
                f"Committed stock reservation missing for product {product_id}.",
                code="INVALID_RESERVATION_STATE",
            )
        inv = inventories.get(product_id)
        if inv is None:
            raise ConflictError(
                f"Inventory record missing for product {product_id}.",
                code="INVENTORY_RECORD_MISSING",
            )
        if res.qty < qty_to_return:
            raise ConflictError(
                f"Stock reservation quantity underflow for product {product_id}.",
                code="INVENTORY_UNDERFLOW",
            )

        inv.on_hand_qty = (inv.on_hand_qty + qty_to_return).quantize(_QTY_SCALE)
        inv.version = (inv.version or 0) + 1
        inv.updated_at = now

        if res.qty == qty_to_return:
            res.status = StockReservationStatus.RELEASED.value
        else:
            res.qty = (res.qty - qty_to_return).quantize(_QTY_SCALE)

        movements_out.append(
            InventoryMovementModel(
                id=uuid4(),
                product_id=product_id,
                delta_qty=qty_to_return,
                reason=InventoryMovementReason.ORDER_CANCEL.value,
                reference_id=order.id,
                note=note,
                actor_user_id=actor_user_id,
                created_at=now,
            )
        )
        return res

    async def _cancel_order_in_tx(
        self,
        repo: OrdersRepository,
        *,
        order: OrderModel,
        slot: FulfilmentSlotModel | None,
        now: datetime,
        actor_user_id: UUID,
        actor_role: str,
        refund_reason: str,
        audit_action: str,
        history_reason: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> _PendingRefundTask | None:
        if refund_reason != "CUSTOMER_SELF_CANCEL" and actor_role not in {
            UserRole.STORE_MANAGER.value,
            UserRole.ADMIN.value,
        }:
            raise PermissionDeniedError(
                "Store Manager or Admin role is required to cancel an order.",
                code="INSUFFICIENT_PERMISSIONS",
            )
        previous_status = order.status
        if slot is not None and slot.reserved_count > 0:
            slot.reserved_count -= 1

        order_items = await repo.list_order_items(order.id)
        item_product_ids = sorted({item.product_id for item in order_items})
        inventories = await repo.lock_inventory_items_ordered(item_product_ids)
        reservations = await repo.get_stock_reservations_for_order(order.id, for_update=True)
        missing_inv_ids = sorted(
            {
                r.product_id
                for r in reservations
                if r.status
                in (StockReservationStatus.COMMITTED.value, StockReservationStatus.ACTIVE.value)
                and r.product_id not in inventories
            }
        )
        if missing_inv_ids:
            inventories.update(await repo.lock_inventory_items_ordered(missing_inv_ids))
        movements: list[InventoryMovementModel] = []
        for res in reservations:
            qty = res.qty.quantize(_QTY_SCALE)
            if res.status == StockReservationStatus.COMMITTED.value:
                inv = inventories.get(res.product_id)
                if inv is None:
                    raise ConflictError(
                        f"Inventory record missing for product {res.product_id}.",
                        code="INVENTORY_RECORD_MISSING",
                    )
                inv.on_hand_qty = (inv.on_hand_qty + qty).quantize(_QTY_SCALE)
                inv.version = (inv.version or 0) + 1
                inv.updated_at = now
                res.status = StockReservationStatus.RELEASED.value
                movements.append(
                    InventoryMovementModel(
                        id=uuid4(),
                        product_id=res.product_id,
                        delta_qty=qty,
                        reason=InventoryMovementReason.ORDER_CANCEL.value,
                        reference_id=order.id,
                        note=f"Released committed stock on order {order.order_number} cancellation",
                        actor_user_id=actor_user_id,
                        created_at=now,
                    )
                )
            elif res.status == StockReservationStatus.ACTIVE.value:
                inv = inventories.get(res.product_id)
                if inv is not None and inv.reserved_qty >= qty:
                    inv.reserved_qty = (inv.reserved_qty - qty).quantize(_QTY_SCALE)
                    inv.version = (inv.version or 0) + 1
                    inv.updated_at = now
                res.status = StockReservationStatus.RELEASED.value

        if movements:
            await repo.add_inventory_movements(movements)

        if order.promotion_id is not None:
            promo = await repo.get_promotion_by_id(order.promotion_id, for_update=True)
            redemption = await repo.get_promotion_redemption_by_order_id(order.id, for_update=True)
            if redemption is not None:
                await repo.delete_promotion_redemption(redemption)
                if promo is not None and promo.current_uses > 0:
                    promo.current_uses -= 1

        if (order.loyalty_points_redeemed or 0) > 0:
            tx_session = getattr(repo, "_session", None)
            if isinstance(tx_session, AsyncSession):
                from app.modules.loyalty.service import restore_redeemed_points_on_cancel_in_tx

                await restore_redeemed_points_on_cancel_in_tx(
                    tx_session,
                    order=order,
                    reason=(
                        f"Restored {order.loyalty_points_redeemed} redeemed points on "
                        f"order {order.order_number} cancellation"
                    ),
                    actor_user_id=actor_user_id,
                    now=now,
                )

        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is None or payment.status not in (
            PaymentStatus.SUCCEEDED.value,
            PaymentStatus.PARTIALLY_REFUNDED.value,
            PaymentStatus.REFUNDED.value,
        ):
            raise ConflictError(
                "Order does not have a captured payment eligible for refund.",
                code="INVALID_PAYMENT_STATE",
            )
        existing_refunds = await repo.list_refunds_for_order(order.id, for_update=True)
        if any(r.status == RefundStatus.PENDING.value for r in existing_refunds):
            raise ConflictError(
                "Cannot cancel order while a refund is pending or quarantined.",
                code="PENDING_REFUND_IN_PROGRESS",
            )
        succeeded_sum = quantize_eur(
            sum(
                (r.amount for r in existing_refunds if r.status == RefundStatus.SUCCEEDED.value),
                start=ZERO_EUR,
            )
        )
        remaining_refundable = max(
            ZERO_EUR,
            quantize_eur(quantize_eur(payment.amount_captured) - succeeded_sum),
        )
        pending_refund = await self._prepare_refund_in_tx(
            repo,
            order=order,
            refund_amount=remaining_refundable,
            reason=refund_reason,
            actor_user_id=actor_user_id,
            now=now,
            email_event="ORDER_CANCELLED",
            email_dedupe_key=f"order_cancelled:{order.id}",
        )

        order.status = OrderStatus.CANCELLED.value
        order.version = (order.version or 1) + 1
        order.updated_at = now
        await self._record_transition_logs(
            repo,
            order=order,
            from_status=previous_status,
            to_status=OrderStatus.CANCELLED.value,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            audit_action=audit_action,
            history_reason=history_reason,
            now=now,
            ip_address=ip_address,
            request_id=request_id,
            extra_after={"refund_reason": refund_reason} if pending_refund else None,
        )
        if pending_refund is None:
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"order_cancelled:{order.id}",
                    payload={
                        "event": "ORDER_CANCELLED",
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "customer_id": str(order.customer_id),
                        "refund_amount": "0.00",
                    },
                    next_retry_at=now,
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    created_at=now,
                )
            )
        return pending_refund

    async def _pack_order_in_tx(
        self,
        repo: OrdersRepository,
        *,
        order: OrderModel,
        now: datetime,
        actor_user_id: UUID,
        actor_role: str,
        history_reason: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> _PendingRefundTask | None:
        items = await repo.list_order_items(order.id, for_update=True)
        if not items:
            raise ConflictError("Order has no line items to pack.", code="ALL_ITEMS_OUT_OF_STOCK")

        unresolved = [
            str(item.id) for item in items if item.pick_status == PickStatus.PENDING.value
        ]
        if unresolved:
            raise ConflictError(
                "All order items must be resolved before packing the order.",
                code="UNRESOLVED_ORDER_ITEMS",
                details=[{"unresolved_item_ids": unresolved}],
            )

        fulfilled_count = sum(
            1
            for item in items
            if item.pick_status in (PickStatus.PICKED.value, PickStatus.SUBSTITUTED.value)
        )
        if fulfilled_count == 0:
            raise ConflictError(
                "Cannot pack an order when all items are out of stock; cancel the order instead.",
                code="ALL_ITEMS_OUT_OF_STOCK",
            )

        substitutions = await repo.list_substitutions_for_order(order.id)
        out_of_stock_refund = sum(
            (
                item.line_total
                for item in items
                if item.pick_status == PickStatus.OUT_OF_STOCK.value
            ),
            start=ZERO_EUR,
        )
        partial_pick_refund = ZERO_EUR
        for item in items:
            if (
                item.pick_status == PickStatus.PICKED.value
                and item.picked_qty is not None
                and item.picked_qty < item.ordered_qty
            ):
                fulfilled_line = quantize_eur(
                    (item.line_total * item.picked_qty) / item.ordered_qty
                )
                line_refund = min(
                    quantize_eur(item.line_total),
                    max(ZERO_EUR, quantize_eur(item.line_total - fulfilled_line)),
                )
                partial_pick_refund += line_refund
        sub_refund = sum((sub.refund_delta_eur for sub in substitutions), start=ZERO_EUR)
        refund_amount = quantize_eur(out_of_stock_refund + partial_pick_refund + sub_refund)

        pending_refund: _PendingRefundTask | None = None
        if refund_amount > ZERO_EUR:
            pending_refund = await self._prepare_refund_in_tx(
                repo,
                order=order,
                refund_amount=refund_amount,
                reason="PICKING_ADJUSTMENT",
                actor_user_id=actor_user_id,
                now=now,
                email_event="ORDER_ADJUSTMENT_REFUND",
                email_dedupe_key=f"picking_adjustment_refund:{order.id}",
            )

        previous_status = order.status
        order.status = OrderStatus.PACKED.value
        order.version = (order.version or 1) + 1
        order.updated_at = now
        await self._record_transition_logs(
            repo,
            order=order,
            from_status=previous_status,
            to_status=OrderStatus.PACKED.value,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            audit_action="ORDER_PACKED",
            history_reason=history_reason,
            now=now,
            ip_address=ip_address,
            request_id=request_id,
            extra_after={"refund_amount": f"{refund_amount:.2f}"},
        )
        await repo.enqueue_outbox_job_idempotent(
            OutboxJobModel(
                id=uuid4(),
                job_type="SEND_EMAIL",
                dedupe_key=f"order_packed:{order.id}",
                payload={
                    "event": "ORDER_PACKED",
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "customer_id": str(order.customer_id),
                    "adjustment_refund_amount": f"{refund_amount:.2f}",
                },
                next_retry_at=now,
                status="PENDING",
                attempts=0,
                max_attempts=5,
                created_at=now,
            )
        )
        return pending_refund

    async def _prepare_refund_in_tx(
        self,
        repo: OrdersRepository,
        *,
        order: OrderModel,
        refund_amount: Decimal,
        reason: str,
        actor_user_id: UUID,
        now: datetime,
        email_event: str,
        email_dedupe_key: str,
    ) -> _PendingRefundTask | None:
        if refund_amount <= ZERO_EUR:
            return None

        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is None or payment.status not in (
            PaymentStatus.SUCCEEDED.value,
            PaymentStatus.PARTIALLY_REFUNDED.value,
        ):
            raise ConflictError(
                "Order does not have a captured payment eligible for refund.",
                code="INVALID_PAYMENT_STATE",
            )

        existing_refunds = await repo.list_refunds_for_order(order.id, for_update=True)
        committed_or_pending = compute_committed_refunds(existing_refunds)
        if quantize_eur(committed_or_pending + refund_amount) > quantize_eur(
            payment.amount_captured
        ):
            raise ConflictError(
                "Requested refund exceeds remaining captured payment amount.",
                code="REFUND_EXCEEDS_CAPTURED",
            )

        lease_token = f"direct:{uuid4()}"
        refund = RefundModel(
            id=uuid4(),
            payment_id=payment.id,
            order_id=order.id,
            stripe_refund_id=None,
            amount=refund_amount,
            reason=reason,
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=actor_user_id,
            locked_by=lease_token,
            lease_expires_at=now + _REFUND_LEASE_TTL,
            created_at=now,
        )
        await repo.add_refund(refund)
        return _PendingRefundTask(
            refund_id=refund.id,
            order_id=order.id,
            order_number=order.order_number,
            customer_id=order.customer_id,
            payment_intent_id=payment.stripe_payment_intent_id,
            amount_eur=refund_amount,
            reason=reason,
            email_event=email_event,
            email_dedupe_key=email_dedupe_key,
            lease_token=lease_token,
        )

    async def _execute_and_finalize_refund(
        self,
        task: _PendingRefundTask,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> None:
        try:
            stripe_result = await self._payment_gateway.create_refund(
                payment_intent_id=task.payment_intent_id,
                amount_cents=to_stripe_cents(task.amount_eur),
                reason=task.reason,
                idempotency_key=f"refund_{task.refund_id}",
            )
        except ValidationDomainError as exc:
            await self._mark_refund_failed(
                task,
                error_message=exc.message,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
            )
            return
        except (ExternalServiceUnavailableError, TimeoutError, OSError):
            # Release direct execution lease cleanly so recovery worker can retry.
            async with self._uow_factory() as release_uow:
                release_repo = self._repo_factory(release_uow.session)
                await release_repo.release_pending_refund_lease(
                    refund_id=task.refund_id,
                    lease_owner=task.lease_token,
                )
                await release_uow.commit()
            return

        classification = classify_stripe_refund_result(
            stripe_result,
            expected_amount_eur=task.amount_eur,
        )
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(task.order_id, for_update=True)
            payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)

            target_refund = next((r for r in refunds if r.id == task.refund_id), None)
            if target_refund is not None and target_refund.status == RefundStatus.PENDING.value:
                target_refund.locked_by = None
                target_refund.lease_expires_at = None

                if classification == "FAILED":
                    if stripe_result.stripe_refund_id:
                        target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                    target_refund.status = RefundStatus.FAILED.value
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action=f"REFUND_FAILED_{task.reason}",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={"refund_status": RefundStatus.PENDING.value},
                                after_state={
                                    "refund_id": str(task.refund_id),
                                    "refund_status": RefundStatus.FAILED.value,
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "provider_status": stripe_result.status,
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                elif classification == "AMOUNT_MISMATCH":
                    target_refund.locked_by = "quarantine:amount_mismatch"
                    target_refund.lease_expires_at = None
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action=f"REFUND_AMOUNT_MISMATCH_{task.reason}",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={
                                    "expected_amount_cents": to_stripe_cents(task.amount_eur),
                                },
                                after_state={
                                    "refund_id": str(task.refund_id),
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "returned_amount_cents": stripe_result.amount_cents,
                                    "provider_status": stripe_result.status,
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                elif classification == "PENDING":
                    if stripe_result.stripe_refund_id:
                        target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action=f"REFUND_PENDING_{task.reason}",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={"refund_status": RefundStatus.PENDING.value},
                                after_state={
                                    "refund_id": str(task.refund_id),
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "provider_status": stripe_result.status,
                                    "amount": f"{task.amount_eur:.2f}",
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                else:
                    target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                    target_refund.status = RefundStatus.SUCCEEDED.value

                    if payment is not None:
                        recompute_payment_refund_totals(payment, refunds, now=now)

                    if order is not None:
                        if isinstance(uow.session, AsyncSession):
                            from app.modules.loyalty.service import (
                                reverse_earned_points_on_refund_in_tx,
                            )

                            await reverse_earned_points_on_refund_in_tx(
                                uow.session,
                                order=order,
                                refund=target_refund,
                                now=now,
                            )
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action=f"REFUND_SUCCEEDED_{task.reason}",
                                entity_type="order",
                                entity_id=order.id,
                                before_state=None,
                                after_state={
                                    "refund_id": str(task.refund_id),
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "amount": f"{task.amount_eur:.2f}",
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                        await repo.enqueue_outbox_job_idempotent(
                            OutboxJobModel(
                                id=uuid4(),
                                job_type="SEND_EMAIL",
                                dedupe_key=task.email_dedupe_key,
                                payload={
                                    "event": task.email_event,
                                    "order_id": str(order.id),
                                    "order_number": order.order_number,
                                    "customer_id": str(order.customer_id),
                                    "refund_amount": f"{task.amount_eur:.2f}",
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                },
                                next_retry_at=now,
                                status="PENDING",
                                attempts=0,
                                max_attempts=5,
                                created_at=now,
                            )
                        )
            await uow.commit()

    async def _mark_refund_failed(
        self,
        task: _PendingRefundTask,
        *,
        error_message: str,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> None:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            _order = await repo.get_order_by_id(task.order_id, for_update=True)
            _payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)
            target_refund = next((r for r in refunds if r.id == task.refund_id), None)
            if target_refund is not None and target_refund.status == RefundStatus.PENDING.value:
                target_refund.status = RefundStatus.FAILED.value
                target_refund.locked_by = None
                target_refund.lease_expires_at = None
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        action=f"REFUND_FAILED_{task.reason}",
                        entity_type="order",
                        entity_id=task.order_id,
                        before_state={"refund_status": RefundStatus.PENDING.value},
                        after_state={
                            "refund_id": str(task.refund_id),
                            "refund_status": RefundStatus.FAILED.value,
                            "error": error_message,
                        },
                        ip_address=ip_address,
                        request_id=request_id,
                        created_at=now,
                    )
                )
            await uow.commit()

    async def _record_transition_logs(
        self,
        repo: OrdersRepository,
        *,
        order: OrderModel,
        from_status: str,
        to_status: str,
        actor_user_id: UUID,
        actor_role: str,
        audit_action: str,
        history_reason: str,
        now: datetime,
        ip_address: str | None,
        request_id: str | None,
        extra_after: dict[str, Any] | None = None,
    ) -> None:
        await record_order_transition_logs(
            repo,
            order=order,
            from_status=from_status,
            to_status=to_status,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            audit_action=audit_action,
            history_reason=history_reason,
            now=now,
            ip_address=ip_address,
            request_id=request_id,
            extra_after=extra_after,
        )

    async def _load_order_detail(self, order_id: UUID) -> OrderDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            return await self._hydrate_order_detail(repo, order)

    async def _build_order_list_response(
        self,
        repo: OrdersRepository,
        *,
        orders: list[OrderModel],
        total: int,
        limit: int,
        offset: int,
    ) -> OrderListResponse:
        order_ids = [o.id for o in orders]
        slot_ids = [o.slot_id for o in orders]
        slots_by_id = await repo.list_slots_by_ids(slot_ids)
        counts_by_order = await repo.count_order_items_by_order_ids(order_ids)

        items = [
            self._to_order_summary(
                order=order,
                slot=slots_by_id.get(order.slot_id),
                item_count=counts_by_order.get(order.id, 0),
            )
            for order in orders
        ]
        return OrderListResponse(items=items, total=total, limit=limit, offset=offset)

    async def _hydrate_order_detail(
        self,
        repo: OrdersRepository,
        order: OrderModel,
    ) -> OrderDetailResponse:
        return await hydrate_order_detail(repo, order)

    @staticmethod
    def _to_order_summary(
        *,
        order: OrderModel,
        slot: FulfilmentSlotModel | None,
        item_count: int,
    ) -> OrderSummaryResponse:
        return to_order_summary(order=order, slot=slot, item_count=item_count)


async def record_order_transition_logs(
    repo: OrdersRepository,
    *,
    order: OrderModel,
    from_status: str,
    to_status: str,
    actor_user_id: UUID,
    actor_role: str,
    audit_action: str,
    history_reason: str,
    now: datetime,
    ip_address: str | None,
    request_id: str | None,
    extra_after: dict[str, Any] | None = None,
) -> None:
    """Append immutable OrderStatusHistoryModel and AuditLogModel rows for a state transition."""
    await repo.add_order_status_history(
        OrderStatusHistoryModel(
            id=uuid4(),
            order_id=order.id,
            from_status=from_status,
            to_status=to_status,
            changed_by_user_id=actor_user_id,
            reason=history_reason,
            created_at=now,
        )
    )
    after_state: dict[str, Any] = {
        "status": to_status,
        "version": order.version,
        "reason": history_reason,
    }
    if extra_after:
        after_state.update(extra_after)
    await repo.add_audit_log(
        AuditLogModel(
            id=uuid4(),
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=audit_action,
            entity_type="order",
            entity_id=order.id,
            before_state={"status": from_status},
            after_state=after_state,
            ip_address=ip_address,
            request_id=request_id,
            created_at=now,
        )
    )


def to_slot_summary(slot: FulfilmentSlotModel | None) -> OrderSlotSummaryResponse | None:
    """Serialize an optional FulfilmentSlotModel into OrderSlotSummaryResponse."""
    if slot is None:
        return None
    return OrderSlotSummaryResponse(
        id=slot.id,
        slot_type=FulfilmentType(slot.slot_type),
        slot_date=slot.slot_date,
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        cutoff_at=slot.cutoff_at,
    )


def to_order_summary(
    *,
    order: OrderModel,
    slot: FulfilmentSlotModel | None,
    item_count: int,
) -> OrderSummaryResponse:
    """Convert OrderModel, optional slot, and item count into OrderSummaryResponse."""
    return OrderSummaryResponse(
        id=order.id,
        order_number=order.order_number,
        customer_id=order.customer_id,
        slot_id=order.slot_id,
        fulfilment_type=FulfilmentType(order.fulfilment_type),
        status=OrderStatus(order.status),
        subtotal_incl_vat=order.subtotal_incl_vat,
        discount_amount=order.discount_amount,
        loyalty_points_redeemed=(order.loyalty_points_redeemed or 0),
        loyalty_discount_amount=(
            order.loyalty_discount_amount if order.loyalty_discount_amount is not None else ZERO_EUR
        ),
        delivery_fee_incl_vat=order.delivery_fee_incl_vat,
        delivery_fee_vat=order.delivery_fee_vat,
        deposit_total=order.deposit_total,
        vat_total=order.vat_total,
        total_amount=order.total_amount,
        item_count=item_count,
        version=order.version,
        slot=to_slot_summary(slot),
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


async def hydrate_order_detail(
    repo: OrdersRepository,
    order: OrderModel,
) -> OrderDetailResponse:
    """Hydrate full OrderDetailResponse (items, substitutions, fulfilment, history, payment)."""
    items = await repo.list_order_items(order.id)
    substitutions = await repo.list_substitutions_for_order(order.id)
    sub_by_item_id = {sub.order_item_id: sub for sub in substitutions}
    slot = await repo.get_slot_by_id(order.slot_id)
    history = await repo.list_order_status_history(order.id)
    payment = await repo.get_payment_by_order_id(order.id)
    refunds = await repo.list_refunds_for_order(order.id) if payment is not None else []

    delivery_resp: DeliveryFulfilmentSnapshotResponse | None = None
    collection_resp: CollectionFulfilmentSnapshotResponse | None = None
    if order.fulfilment_type == FulfilmentType.DELIVERY.value:
        delivery = await repo.get_delivery_fulfilment_by_order(order.id)
        if delivery is not None:
            attempts = await repo.list_delivery_attempts_for_order(order.id)
            delivery_resp = DeliveryFulfilmentSnapshotResponse(
                recipient_name=delivery.recipient_name,
                phone=delivery.phone,
                line_1=delivery.line_1,
                line_2=delivery.line_2,
                city=delivery.city,
                county=delivery.county,
                eircode=delivery.eircode,
                delivery_notes=delivery.delivery_notes,
                driver_name=delivery.driver_name,
                status=DeliveryFulfilmentStatus(delivery.status),
                pii_masked_at=delivery.pii_masked_at,
                dispatched_at=delivery.dispatched_at,
                delivered_at=delivery.delivered_at,
                attempts=[
                    DeliveryAttemptResponse(
                        id=attempt.id,
                        order_id=attempt.order_id,
                        attempt_number=attempt.attempt_number,
                        driver_name=attempt.driver_name,
                        outcome=DeliveryAttemptOutcome(attempt.outcome),
                        failure_reason=attempt.failure_reason,
                        dispatched_by_user_id=attempt.dispatched_by_user_id,
                        completed_by_user_id=attempt.completed_by_user_id,
                        dispatched_at=attempt.dispatched_at,
                        completed_at=attempt.completed_at,
                    )
                    for attempt in attempts
                ],
            )
    else:
        collection = await repo.get_collection_fulfilment_by_order(order.id)
        if collection is not None:
            collection_resp = CollectionFulfilmentSnapshotResponse(
                pickup_code=collection.pickup_code,
                staging_zone=collection.staging_zone,
                status=CollectionFulfilmentStatus(collection.status),
                ready_at=collection.ready_at,
                collected_at=collection.collected_at,
                verified_by_user_id=collection.verified_by_user_id,
            )

    summary = to_order_summary(order=order, slot=slot, item_count=len(items))
    return OrderDetailResponse(
        **summary.model_dump(),
        promotion_id=order.promotion_id,
        customer_notes=order.customer_notes,
        items=[
            OrderItemResponse(
                id=item.id,
                product_id=item.product_id,
                product_name_snapshot=item.product_name_snapshot,
                sku_snapshot=item.sku_snapshot,
                tax_category_code_snapshot=item.tax_category_code_snapshot,
                pricing_unit=PricingUnit(item.pricing_unit),
                ordered_qty=item.ordered_qty,
                picked_qty=item.picked_qty,
                actual_weight_grams=item.actual_weight_grams,
                unit_price_incl_vat=item.unit_price_incl_vat,
                discount_allocated=item.discount_allocated,
                vat_rate=item.vat_rate,
                vat_amount=item.vat_amount,
                deposit_amount=item.deposit_amount,
                line_total=item.line_total,
                substitution_pref=SubstitutionPreference(item.substitution_pref),
                pick_status=PickStatus(item.pick_status),
                substitution=(
                    OrderSubstitutionResponse(
                        id=sub.id,
                        order_item_id=sub.order_item_id,
                        original_product_id=sub.original_product_id,
                        substitute_product_id=sub.substitute_product_id,
                        substitute_name_snapshot=sub.substitute_name_snapshot,
                        original_unit_price=sub.original_unit_price,
                        substitute_unit_price=sub.substitute_unit_price,
                        refund_delta_eur=sub.refund_delta_eur,
                        picker_user_id=sub.picker_user_id,
                        created_at=sub.created_at,
                    )
                    if (sub := sub_by_item_id.get(item.id)) is not None
                    else None
                ),
            )
            for item in items
        ],
        delivery_fulfilment=delivery_resp,
        collection_fulfilment=collection_resp,
        status_history=[
            OrderStatusHistoryResponse(
                id=entry.id,
                from_status=(
                    OrderStatus(entry.from_status) if entry.from_status is not None else None
                ),
                to_status=OrderStatus(entry.to_status),
                changed_by_user_id=entry.changed_by_user_id,
                reason=entry.reason,
                created_at=entry.created_at,
            )
            for entry in history
        ],
        payment=(
            OrderPaymentSummaryResponse(
                id=payment.id,
                stripe_payment_intent_id=payment.stripe_payment_intent_id,
                status=PaymentStatus(payment.status),
                amount_authorized=payment.amount_authorized,
                amount_captured=payment.amount_captured,
                amount_refunded=payment.amount_refunded,
                currency=payment.currency,
                refunds=[
                    OrderRefundResponse(
                        id=refund.id,
                        stripe_refund_id=refund.stripe_refund_id,
                        amount=refund.amount,
                        reason=refund.reason,
                        status=RefundStatus(refund.status),
                        initiated_by_user_id=refund.initiated_by_user_id,
                        created_at=refund.created_at,
                    )
                    for refund in refunds
                ],
            )
            if payment is not None
            else None
        ),
    )
