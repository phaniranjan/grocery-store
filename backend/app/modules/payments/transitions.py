from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur, to_stripe_cents
from app.modules.audit.models import AuditLogModel
from app.modules.checkout.gateway import StripeRefundResult
from app.modules.checkout.models import CHECKOUT_CONFIRM_ENDPOINT, IdempotencyStatus
from app.modules.checkout.repository import CheckoutRepository
from app.modules.checkout.schemas import CheckoutConfirmResponse
from app.modules.inventory.models import InventoryMovementModel, InventoryMovementReason
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    OrderModel,
    OrderStatus,
    OrderStatusHistoryModel,
    StockReservationModel,
    StockReservationStatus,
)
from app.modules.payments.models import PaymentModel, PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.repository import PaymentWebhookRepository
from app.modules.slots.models import FulfilmentType

_QTY_SCALE = Decimal("0.001")


def compute_committed_refunds(refunds: Sequence[RefundModel]) -> Decimal:
    """Return total EUR across PENDING and SUCCEEDED refunds for cap enforcement."""
    return quantize_eur(
        sum(
            (
                r.amount
                for r in refunds
                if r.status in (RefundStatus.PENDING.value, RefundStatus.SUCCEEDED.value)
            ),
            start=ZERO_EUR,
        )
    )


def classify_stripe_refund_result(
    result: StripeRefundResult,
    *,
    expected_amount_eur: Decimal,
) -> Literal["SUCCEEDED", "PENDING", "FAILED", "AMOUNT_MISMATCH"]:
    """Validate returned Stripe refund minor-unit amount and normalize provider status."""
    expected_cents = to_stripe_cents(expected_amount_eur)
    if result.amount_cents != expected_cents:
        return "AMOUNT_MISMATCH"
    normalized = result.status.strip().lower()
    if normalized == "succeeded":
        return "SUCCEEDED"
    if normalized in ("failed", "canceled"):
        return "FAILED"
    return "PENDING"


def recompute_payment_refund_totals(
    payment: PaymentModel,
    refunds: Sequence[RefundModel],
    *,
    now: datetime,
) -> None:
    """Recompute cumulative amount_refunded and PARTIALLY_REFUNDED/REFUNDED status."""
    succeeded_sum = sum(
        (r.amount for r in refunds if r.status == RefundStatus.SUCCEEDED.value),
        start=ZERO_EUR,
    )
    payment.amount_refunded = min(
        quantize_eur(payment.amount_captured),
        quantize_eur(succeeded_sum),
    )
    if payment.amount_captured > ZERO_EUR and payment.amount_refunded >= payment.amount_captured:
        payment.status = PaymentStatus.REFUNDED.value
    elif payment.amount_refunded > ZERO_EUR:
        payment.status = PaymentStatus.PARTIALLY_REFUNDED.value
    payment.updated_at = now


async def build_confirm_response_for_order(
    repo: CheckoutRepository,
    *,
    order: OrderModel,
    payment: PaymentModel,
    reservations: list[StockReservationModel],
    client_secret: str,
    address_id: UUID | None = None,
) -> CheckoutConfirmResponse:
    """Reconstruct CheckoutConfirmResponse for idempotency completion when recovery/webhook wins."""
    normalized_eircode: str | None = None
    pickup_code: str | None = None

    if order.fulfilment_type == FulfilmentType.DELIVERY.value:
        delivery = await repo.get_delivery_fulfilment_by_order(order.id)
        if delivery is not None:
            normalized_eircode = delivery.eircode
    else:
        collection = await repo.get_collection_fulfilment_by_order(order.id)
        if collection is not None:
            pickup_code = collection.pickup_code

    promo_code: str | None = None
    if order.promotion_id is not None:
        promo = await repo.get_promotion_by_id(order.promotion_id, for_update=False)
        if promo is not None:
            promo_code = promo.code

    expires_at = reservations[0].expires_at if reservations else order.created_at
    return CheckoutConfirmResponse(
        order_id=order.id,
        order_number=order.order_number,
        status=OrderStatus(order.status),
        fulfilment_type=FulfilmentType(order.fulfilment_type),
        slot_id=order.slot_id,
        address_id=address_id,
        normalized_eircode=normalized_eircode,
        pickup_code=pickup_code,
        promo_code=promo_code,
        subtotal_incl_vat=order.subtotal_incl_vat,
        discount_amount=order.discount_amount,
        loyalty_points_redeemed=(order.loyalty_points_redeemed or 0),
        loyalty_discount_amount=(
            order.loyalty_discount_amount if order.loyalty_discount_amount is not None else ZERO_EUR
        ),
        estimated_points_earned=0,
        delivery_fee_incl_vat=order.delivery_fee_incl_vat,
        delivery_fee_vat=order.delivery_fee_vat,
        deposit_total=order.deposit_total,
        vat_total=order.vat_total,
        total_amount=order.total_amount,
        payment_intent_id=payment.stripe_payment_intent_id,
        client_secret=client_secret,
        payment_status=PaymentStatus(payment.status),
        reservation_expires_at=expires_at,
        created_at=order.created_at,
    )


async def release_pending_order_holds(
    repo: CheckoutRepository,
    *,
    order_id: UUID,
    now: datetime,
    target_reservation_status: StockReservationStatus,
    target_payment_status: PaymentStatus | None,
    payment_intent_id: str | None,
    history_reason: str,
    audit_action: str,
    actor_user_id: UUID | None = None,
    idempotency_key: str | None = None,
    idempotency_user_id: UUID | None = None,
    idempotency_error_response: tuple[int, dict[str, Any]] | None = None,
) -> bool:
    """Atomically cancel a PENDING_PAYMENT order and release slot, stock, and promo holds once.

    Global lock order:
      `orders FOR UPDATE` -> `fulfilment_slots FOR UPDATE` ->
      `inventory_items FOR UPDATE ORDER BY product_id ASC` ->
      `stock_reservations FOR UPDATE ORDER BY product_id ASC` ->
      `promotions FOR UPDATE` -> `payments FOR UPDATE` -> `idempotency_keys FOR UPDATE`.
    """
    order = await repo.get_order_by_id(order_id, for_update=True)
    if order is None or order.status != OrderStatus.PENDING_PAYMENT.value:
        if (
            order is not None
            and idempotency_key is not None
            and idempotency_user_id is not None
            and idempotency_error_response is not None
        ):
            idem = await repo.get_idempotency_for_update(
                user_id=idempotency_user_id,
                endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                key=idempotency_key,
            )
            if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                idem.status = IdempotencyStatus.COMPLETED.value
                idem.response_status, idem.response_body = idempotency_error_response
        return False

    slot = await repo.get_slot_by_id(order.slot_id, for_update=True)
    if slot is not None and slot.reserved_count > 0:
        slot.reserved_count -= 1

    product_ids = await repo.list_active_reservation_product_ids(order.id)
    inventories = await repo.lock_inventory_items_ordered(product_ids)
    reservations = await repo.get_stock_reservations_for_order(order.id, for_update=True)
    for res in reservations:
        if res.status == StockReservationStatus.ACTIVE.value:
            inv = inventories.get(res.product_id)
            if inv is None:
                raise ConflictError(
                    f"Inventory record missing for reserved product {res.product_id}.",
                    code="INVENTORY_RECORD_MISSING",
                )
            requested_qty = res.qty.quantize(_QTY_SCALE)
            if inv.reserved_qty < requested_qty:
                raise ConflictError(
                    f"Reserved inventory underflow for product {res.product_id}.",
                    code="INVENTORY_UNDERFLOW",
                )
            inv.reserved_qty = (inv.reserved_qty - requested_qty).quantize(_QTY_SCALE)
            inv.version = (inv.version or 0) + 1
            inv.updated_at = now
            res.status = target_reservation_status.value

    if order.promotion_id is not None:
        promo = await repo.get_promotion_by_id(order.promotion_id, for_update=True)
        redemption = await repo.get_promotion_redemption_by_order_id(order.id, for_update=True)
        if redemption is not None:
            await repo.delete_promotion_redemption(redemption)
            if promo is not None and promo.current_uses > 0:
                promo.current_uses -= 1

    if (order.loyalty_points_redeemed or 0) > 0:
        session = getattr(repo, "_session", None)
        if isinstance(session, AsyncSession):
            from app.modules.loyalty.service import restore_redeemed_points_on_cancel_in_tx

            await restore_redeemed_points_on_cancel_in_tx(
                session,
                order=order,
                reason=(
                    f"Restored {order.loyalty_points_redeemed} redeemed points on "
                    f"order {order.order_number} cancellation"
                ),
                actor_user_id=actor_user_id,
                now=now,
            )

    if target_payment_status is not None:
        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is not None:
            if payment.status not in (
                PaymentStatus.SUCCEEDED.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
                PaymentStatus.REFUNDED.value,
            ):
                payment.status = target_payment_status.value
                payment.updated_at = now
        elif payment_intent_id is not None:
            await repo.add_payment(
                PaymentModel(
                    id=uuid4(),
                    order_id=order.id,
                    stripe_payment_intent_id=payment_intent_id,
                    status=target_payment_status.value,
                    amount_authorized=order.total_amount,
                    amount_captured=ZERO_EUR,
                    amount_refunded=ZERO_EUR,
                    currency="EUR",
                    created_at=now,
                    updated_at=now,
                )
            )

    order.status = OrderStatus.CANCELLED.value
    order.version = (order.version or 1) + 1
    order.updated_at = now

    await repo.add_order_status_history(
        OrderStatusHistoryModel(
            id=uuid4(),
            order_id=order.id,
            from_status=OrderStatus.PENDING_PAYMENT.value,
            to_status=OrderStatus.CANCELLED.value,
            changed_by_user_id=actor_user_id,
            reason=history_reason,
            created_at=now,
        )
    )
    await repo.add_audit_log(
        AuditLogModel(
            id=uuid4(),
            actor_user_id=actor_user_id,
            actor_role=None,
            action=audit_action,
            entity_type="order",
            entity_id=order.id,
            before_state={"status": OrderStatus.PENDING_PAYMENT.value},
            after_state={
                "status": OrderStatus.CANCELLED.value,
                "reservation_status": target_reservation_status.value,
            },
            created_at=now,
        )
    )

    if (
        idempotency_key is not None
        and idempotency_user_id is not None
        and idempotency_error_response is not None
    ):
        idem = await repo.get_idempotency_for_update(
            user_id=idempotency_user_id,
            endpoint=CHECKOUT_CONFIRM_ENDPOINT,
            key=idempotency_key,
        )
        if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
            idem.status = IdempotencyStatus.COMPLETED.value
            idem.response_status, idem.response_body = idempotency_error_response
    else:
        in_prog = await repo.get_idempotency_by_order_id_in_progress(
            order.id,
            endpoint=CHECKOUT_CONFIRM_ENDPOINT,
            for_update=True,
        )
        if in_prog is not None:
            in_prog.status = IdempotencyStatus.COMPLETED.value
            in_prog.response_status = 422
            in_prog.response_body = {
                "error": {
                    "code": "PAYMENT_REJECTED",
                    "message": history_reason,
                    "details": [{"order_id": str(order.id)}],
                }
            }
    return True


async def confirm_pending_order_payment(
    repo: PaymentWebhookRepository,
    *,
    order_id: UUID,
    payment_intent_id: str,
    now: datetime,
    history_reason: str,
    amount_captured_eur: Decimal | None = None,
    client_secret: str | None = None,
) -> Literal["CONFIRMED", "ALREADY_CONFIRMED", "CANCELLED_RACE", "NOT_FOUND"]:
    """Transition a PENDING_PAYMENT order to CONFIRMED with idempotent stock commit and outbox.

    Global lock order:
      `orders FOR UPDATE` -> `inventory_items FOR UPDATE ORDER BY product_id ASC` ->
      `stock_reservations FOR UPDATE ORDER BY product_id ASC` ->
      `payments FOR UPDATE` -> `idempotency_keys FOR UPDATE`.
    """
    order = await repo.get_order_by_id(order_id, for_update=True)
    if order is None:
        return "NOT_FOUND"
    if order.status == OrderStatus.CANCELLED.value:
        return "CANCELLED_RACE"
    if order.status != OrderStatus.PENDING_PAYMENT.value:
        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is None:
            raise ConflictError(
                "Confirmed order is missing an associated payment record.",
                code="INVALID_PAYMENT_STATE",
            )
        if payment.stripe_payment_intent_id != payment_intent_id:
            raise ConflictError(
                "PaymentIntent does not match the order's stored payment record.",
                code="PAYMENT_INTENT_MISMATCH",
            )
        if payment.status in (
            PaymentStatus.SUCCEEDED.value,
            PaymentStatus.PARTIALLY_REFUNDED.value,
            PaymentStatus.REFUNDED.value,
        ):
            return "ALREADY_CONFIRMED"
        if order.status == OrderStatus.PARTIALLY_REFUNDED.value or payment.status in (
            PaymentStatus.FAILED.value,
            PaymentStatus.CANCELLED.value,
        ):
            raise ConflictError(
                "Cannot mark a failed, cancelled, or partially refunded payment as SUCCEEDED.",
                code="INVALID_PAYMENT_STATE",
            )
        captured = quantize_eur(
            amount_captured_eur if amount_captured_eur is not None else order.total_amount
        )
        if captured != quantize_eur(order.total_amount):
            raise ValidationDomainError(
                "Captured payment amount does not match order total.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        payment.status = PaymentStatus.SUCCEEDED.value
        payment.amount_captured = max(payment.amount_captured, captured)
        payment.updated_at = now
        return "ALREADY_CONFIRMED"

    captured = quantize_eur(
        amount_captured_eur if amount_captured_eur is not None else order.total_amount
    )
    if captured != quantize_eur(order.total_amount):
        raise ValidationDomainError(
            "Captured payment amount does not match order total.",
            code="PAYMENT_AMOUNT_MISMATCH",
        )

    product_ids = await repo.list_active_reservation_product_ids(order.id)
    inventories = await repo.lock_inventory_items_ordered(product_ids)
    reservations = await repo.get_stock_reservations_for_order(order.id, for_update=True)

    movements: list[InventoryMovementModel] = []
    for res in reservations:
        if res.status == StockReservationStatus.ACTIVE.value:
            inv = inventories.get(res.product_id)
            if inv is None:
                raise ConflictError(
                    f"Inventory record missing for reserved product {res.product_id}.",
                    code="INVENTORY_RECORD_MISSING",
                )
            requested_qty = res.qty.quantize(_QTY_SCALE)
            if inv.on_hand_qty < requested_qty or inv.reserved_qty < requested_qty:
                raise ConflictError(
                    f"Insufficient inventory balance to commit product {res.product_id}.",
                    code="INVENTORY_UNDERFLOW",
                )
            inv.on_hand_qty = (inv.on_hand_qty - requested_qty).quantize(_QTY_SCALE)
            inv.reserved_qty = (inv.reserved_qty - requested_qty).quantize(_QTY_SCALE)
            inv.version = (inv.version or 0) + 1
            inv.updated_at = now
            res.status = StockReservationStatus.COMMITTED.value
            movements.append(
                InventoryMovementModel(
                    id=uuid4(),
                    product_id=res.product_id,
                    delta_qty=-requested_qty,
                    reason=InventoryMovementReason.ORDER_COMMIT.value,
                    reference_id=order.id,
                    note=f"Payment confirmed for order {order.order_number}",
                    actor_user_id=None,
                    created_at=now,
                )
            )
    if movements:
        await repo.add_inventory_movements(movements)

    payment = await repo.get_payment_by_order_id(order.id, for_update=True)
    if payment is None:
        payment = await repo.add_payment(
            PaymentModel(
                id=uuid4(),
                order_id=order.id,
                stripe_payment_intent_id=payment_intent_id,
                status=PaymentStatus.SUCCEEDED.value,
                amount_authorized=order.total_amount,
                amount_captured=captured,
                amount_refunded=ZERO_EUR,
                currency="EUR",
                created_at=now,
                updated_at=now,
            )
        )
    else:
        if payment.stripe_payment_intent_id != payment_intent_id:
            raise ConflictError(
                "PaymentIntent does not match the order's stored payment record.",
                code="PAYMENT_INTENT_MISMATCH",
            )
        payment.status = PaymentStatus.SUCCEEDED.value
        payment.amount_captured = max(payment.amount_captured, captured)
        payment.updated_at = now

    order.status = OrderStatus.CONFIRMED.value
    order.version = (order.version or 1) + 1
    order.updated_at = now

    await repo.add_order_status_history(
        OrderStatusHistoryModel(
            id=uuid4(),
            order_id=order.id,
            from_status=OrderStatus.PENDING_PAYMENT.value,
            to_status=OrderStatus.CONFIRMED.value,
            changed_by_user_id=None,
            reason=history_reason,
            created_at=now,
        )
    )
    await repo.add_audit_log(
        AuditLogModel(
            id=uuid4(),
            actor_user_id=None,
            actor_role=None,
            action="ORDER_PAYMENT_CONFIRMED",
            entity_type="order",
            entity_id=order.id,
            before_state={"status": OrderStatus.PENDING_PAYMENT.value},
            after_state={
                "status": OrderStatus.CONFIRMED.value,
                "payment_intent_id": payment_intent_id,
            },
            created_at=now,
        )
    )
    await repo.enqueue_outbox_job_idempotent(
        OutboxJobModel(
            id=uuid4(),
            job_type="SEND_EMAIL",
            dedupe_key=f"order_confirmed:{order.id}",
            payload={
                "event": "ORDER_CONFIRMED",
                "order_id": str(order.id),
                "order_number": order.order_number,
                "customer_id": str(order.customer_id),
                "total_amount": f"{order.total_amount:.2f}",
            },
            next_retry_at=now,
            status="PENDING",
            attempts=0,
            max_attempts=5,
            created_at=now,
        )
    )

    in_prog = await repo.get_idempotency_by_order_id_in_progress(
        order.id,
        endpoint=CHECKOUT_CONFIRM_ENDPOINT,
        for_update=True,
    )
    if in_prog is not None:
        resolved_secret = client_secret or f"{payment_intent_id}_recovered"
        address_id: UUID | None = None
        if isinstance(in_prog.response_body, dict) and in_prog.response_body.get("address_id"):
            address_id = UUID(str(in_prog.response_body["address_id"]))
        confirm_resp = await build_confirm_response_for_order(
            repo,
            order=order,
            payment=payment,
            reservations=reservations,
            client_secret=resolved_secret,
            address_id=address_id,
        )
        in_prog.status = IdempotencyStatus.COMPLETED.value
        in_prog.response_status = 201
        in_prog.response_body = confirm_resp.model_dump(mode="json")

    return "CONFIRMED"
