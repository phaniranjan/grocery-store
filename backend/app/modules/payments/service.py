import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.checkout.gateway import (
    LocalSimulatedPaymentGateway,
    StripeOperationsGateway,
    StripePaymentIntentSnapshot,
    StripeRefundResult,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    OrderItemModel,
    OrderModel,
    OrderStatus,
    OrderStatusHistoryModel,
    StockReservationModel,
    StockReservationStatus,
)
from app.modules.orders.schemas import OrderPaymentSessionResponse
from app.modules.payments.models import (
    PaymentModel,
    PaymentStatus,
    RefundModel,
    RefundStatus,
    WebhookEventModel,
    WebhookEventStatus,
)
from app.modules.payments.repository import (
    PaymentWebhookRepository,
    SqlAlchemyPaymentWebhookRepository,
)
from app.modules.payments.schemas import (
    StalePaymentRecoverySummary,
    StripeWebhookAckResponse,
)
from app.modules.payments.transitions import (
    classify_stripe_refund_result,
    confirm_pending_order_payment,
    recompute_payment_refund_totals,
    release_pending_order_holds,
)
from app.modules.payments.webhook_signature import verify_stripe_signature

_TERMINAL_OR_SETTLED_PAYMENT_STATUSES = frozenset(
    {
        PaymentStatus.SUCCEEDED.value,
        PaymentStatus.FAILED.value,
        PaymentStatus.CANCELLED.value,
        PaymentStatus.PARTIALLY_REFUNDED.value,
        PaymentStatus.REFUNDED.value,
    }
)
_EXPIRY_RACE_REASON = "EXPIRY_RACE_AUTO_REFUND"
_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")


@dataclass(frozen=True)
class _ExtractedStripeRefund:
    stripe_refund_id: str
    amount_cents: int | None
    currency: str | None
    status: str | None
    payment_intent_id: str | None
    idempotency_key: str | None
    system_reason: str | None


@dataclass(frozen=True)
class _ExtractedStripeEvent:
    payment_intent_id: str | None
    meta_order_id: UUID | None
    currency: str | None
    intent_amount_cents: int | None
    received_amount_cents: int | None
    refunded_amount_cents: int | None
    refunds: tuple[_ExtractedStripeRefund, ...]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _cents_to_eur(cents: int | None) -> Decimal | None:
    if cents is not None and cents >= 0:
        return quantize_eur(Decimal(cents) / Decimal(100))
    return None


def _parse_non_bool_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _parse_uuid(value: Any) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _validate_order_reservations_active(
    *,
    order_items: Sequence[OrderItemModel],
    reservations: Sequence[StockReservationModel],
    now: datetime,
) -> None:
    """Require complete ACTIVE unexpired stock reservation coverage for all order items."""
    required_by_product: dict[UUID, Decimal] = {}
    for item in order_items:
        qty = Decimal(item.ordered_qty).quantize(_QTY_SCALE)
        if qty <= _ZERO_QTY:
            raise ConflictError(
                "Order stock reservations are no longer active.",
                code="RESERVATION_NOT_ACTIVE",
            )
        required_by_product[item.product_id] = (
            required_by_product.get(item.product_id, _ZERO_QTY) + qty
        )

    if not required_by_product or not reservations:
        raise ConflictError(
            "Order stock reservations are no longer active.",
            code="RESERVATION_NOT_ACTIVE",
        )

    reserved_by_product: dict[UUID, Decimal] = {}
    for res in reservations:
        if res.status != StockReservationStatus.ACTIVE.value or res.expires_at <= now:
            raise ConflictError(
                "Order stock reservations are no longer active.",
                code="RESERVATION_NOT_ACTIVE",
            )
        qty = Decimal(res.qty).quantize(_QTY_SCALE)
        if qty <= _ZERO_QTY or res.product_id not in required_by_product:
            raise ConflictError(
                "Order stock reservations are no longer active.",
                code="RESERVATION_NOT_ACTIVE",
            )
        reserved_by_product[res.product_id] = (
            reserved_by_product.get(res.product_id, _ZERO_QTY) + qty
        )

    if reserved_by_product != required_by_product:
        raise ConflictError(
            "Order stock reservations are no longer active.",
            code="RESERVATION_NOT_ACTIVE",
        )


def _extract_event_details(
    event_type: str,
    event_obj: dict[str, Any],
) -> _ExtractedStripeEvent:
    metadata = event_obj.get("metadata")
    meta_order_id = _parse_uuid(metadata.get("order_id")) if isinstance(metadata, dict) else None
    raw_currency = event_obj.get("currency")
    currency = raw_currency.upper() if isinstance(raw_currency, str) and raw_currency else None

    if event_type.startswith("payment_intent."):
        raw_pi = event_obj.get("id")
        pi_id = raw_pi if isinstance(raw_pi, str) and raw_pi else None
        return _ExtractedStripeEvent(
            payment_intent_id=pi_id,
            meta_order_id=meta_order_id,
            currency=currency,
            intent_amount_cents=_parse_non_bool_int(event_obj.get("amount")),
            received_amount_cents=_parse_non_bool_int(event_obj.get("amount_received")),
            refunded_amount_cents=None,
            refunds=(),
        )

    if event_type == "charge.refunded":
        raw_pi = event_obj.get("payment_intent")
        pi_id = raw_pi if isinstance(raw_pi, str) and raw_pi else None
        captured_cents = _parse_non_bool_int(event_obj.get("amount_captured"))
        if captured_cents is None:
            captured_cents = _parse_non_bool_int(event_obj.get("amount"))
        refunds_container = event_obj.get("refunds")
        extracted_refunds: list[_ExtractedStripeRefund] = []
        if isinstance(refunds_container, dict) and isinstance(refunds_container.get("data"), list):
            for entry in refunds_container["data"]:
                if not isinstance(entry, dict):
                    continue
                raw_rid = entry.get("id")
                if not isinstance(raw_rid, str) or not raw_rid:
                    continue
                r_currency = entry.get("currency")
                r_status = entry.get("status")
                r_pi = entry.get("payment_intent")
                raw_r_meta = entry.get("metadata")
                r_meta = raw_r_meta if isinstance(raw_r_meta, dict) else {}
                r_idem = r_meta.get("idempotency_key")
                r_reason = r_meta.get("system_reason")
                extracted_refunds.append(
                    _ExtractedStripeRefund(
                        stripe_refund_id=raw_rid,
                        amount_cents=_parse_non_bool_int(entry.get("amount")),
                        currency=(
                            r_currency.upper()
                            if isinstance(r_currency, str) and r_currency
                            else None
                        ),
                        status=(
                            r_status.strip().lower()
                            if isinstance(r_status, str) and r_status
                            else None
                        ),
                        payment_intent_id=(r_pi if isinstance(r_pi, str) and r_pi else None),
                        idempotency_key=(r_idem if isinstance(r_idem, str) and r_idem else None),
                        system_reason=(
                            r_reason if isinstance(r_reason, str) and r_reason else None
                        ),
                    )
                )
        return _ExtractedStripeEvent(
            payment_intent_id=pi_id,
            meta_order_id=meta_order_id,
            currency=currency,
            intent_amount_cents=captured_cents,
            received_amount_cents=None,
            refunded_amount_cents=_parse_non_bool_int(event_obj.get("amount_refunded")),
            refunds=tuple(extracted_refunds),
        )

    return _ExtractedStripeEvent(
        payment_intent_id=None,
        meta_order_id=meta_order_id,
        currency=currency,
        intent_amount_cents=None,
        received_amount_cents=None,
        refunded_amount_cents=None,
        refunds=(),
    )


def _is_valid_snapshot_for_order(
    snapshot: StripePaymentIntentSnapshot,
    *,
    order_id: UUID,
    total_amount: Decimal,
    expected_pi_id: str | None,
) -> bool:
    if expected_pi_id is not None and snapshot.payment_intent_id != expected_pi_id:
        return False
    if snapshot.currency.upper() != "EUR":
        return False
    expected_cents = to_stripe_cents(total_amount)
    if snapshot.amount_cents != expected_cents:
        return False
    if expected_pi_id is None:
        # Phase B crash recovery without stored PaymentIntent ID requires strict order metadata
        if snapshot.order_id_metadata != str(order_id):
            return False
    elif snapshot.order_id_metadata is not None and snapshot.order_id_metadata != str(order_id):
        return False
    return not (
        snapshot.status.strip().lower() == "succeeded"
        and snapshot.amount_received_cents is not None
        and snapshot.amount_received_cents != expected_cents
    )


def _validate_webhook_event_against_order(
    *,
    event_type: str,
    extracted: _ExtractedStripeEvent,
    order: OrderModel,
    payment: PaymentModel | None,
) -> Decimal | None:
    if extracted.meta_order_id is not None and extracted.meta_order_id != order.id:
        raise ConflictError(
            "Webhook order metadata does not match target order.",
            code="PAYMENT_ORDER_MISMATCH",
        )
    if extracted.payment_intent_id is None:
        raise ValidationDomainError(
            f"{event_type} event is missing PaymentIntent identifier.",
            code="INVALID_WEBHOOK_PAYLOAD",
        )
    if payment is not None and payment.stripe_payment_intent_id != extracted.payment_intent_id:
        raise ConflictError(
            "Webhook PaymentIntent ID does not match stored order payment.",
            code="PAYMENT_INTENT_MISMATCH",
        )
    if extracted.currency is not None and extracted.currency != "EUR":
        raise ValidationDomainError(
            f"Unsupported Stripe event currency '{extracted.currency}'; expected EUR.",
            code="PAYMENT_CURRENCY_MISMATCH",
        )

    expected_cents = to_stripe_cents(order.total_amount)
    if event_type == "payment_intent.succeeded":
        if extracted.currency != "EUR":
            raise ValidationDomainError(
                "payment_intent.succeeded event must declare EUR currency.",
                code="PAYMENT_CURRENCY_MISMATCH",
            )
        if (
            extracted.intent_amount_cents is not None
            and extracted.intent_amount_cents != expected_cents
        ):
            raise ValidationDomainError(
                "payment_intent.succeeded amount does not match order total.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        if extracted.received_amount_cents != expected_cents:
            raise ValidationDomainError(
                "payment_intent.succeeded amount_received does not match order total.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        return _cents_to_eur(extracted.received_amount_cents)

    if event_type.startswith("payment_intent.") and (
        extracted.intent_amount_cents is not None
        and extracted.intent_amount_cents != expected_cents
    ):
        raise ValidationDomainError(
            f"{event_type} amount does not match order total.",
            code="PAYMENT_AMOUNT_MISMATCH",
        )

    if event_type == "charge.refunded":
        if extracted.currency != "EUR":
            raise ValidationDomainError(
                "charge.refunded event must declare EUR currency.",
                code="PAYMENT_CURRENCY_MISMATCH",
            )
        if extracted.intent_amount_cents is None or extracted.refunded_amount_cents is None:
            raise ValidationDomainError(
                "charge.refunded event must include amount_captured/amount and amount_refunded.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )
        if extracted.intent_amount_cents > expected_cents:
            raise ValidationDomainError(
                "charge.refunded captured amount exceeds order total.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        if extracted.refunded_amount_cents > extracted.intent_amount_cents:
            raise ValidationDomainError(
                "charge.refunded cumulative amount_refunded exceeds captured amount.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        for refund_item in extracted.refunds:
            if refund_item.currency is not None and refund_item.currency != "EUR":
                raise ValidationDomainError(
                    f"Unsupported Stripe refund currency '{refund_item.currency}'; expected EUR.",
                    code="PAYMENT_CURRENCY_MISMATCH",
                )
            if (
                refund_item.payment_intent_id is not None
                and refund_item.payment_intent_id != extracted.payment_intent_id
            ):
                raise ConflictError(
                    "Stripe refund PaymentIntent ID does not match charge PaymentIntent.",
                    code="PAYMENT_INTENT_MISMATCH",
                )
    return _cents_to_eur(extracted.intent_amount_cents)


class PaymentLifecycleService:
    """Handles signed Stripe webhooks, post-expiry auto-refunds, and RECOVER_STALE_PAYMENTS."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        gateway: StripeOperationsGateway,
        webhook_secret: str,
        webhook_tolerance_seconds: int = 300,
        repo_factory: Callable[
            [Any], PaymentWebhookRepository
        ] = SqlAlchemyPaymentWebhookRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._gateway = gateway
        self._webhook_secret = webhook_secret
        self._webhook_tolerance_seconds = webhook_tolerance_seconds
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def process_stripe_webhook(
        self,
        *,
        raw_body: bytes,
        signature_header: str | None,
    ) -> StripeWebhookAckResponse:
        """Verify Stripe signature, deduplicate via webhook_events, and apply idempotent state."""
        now = self._now_fn()
        verify_stripe_signature(
            raw_body=raw_body,
            signature_header=signature_header,
            webhook_secret=self._webhook_secret,
            tolerance_seconds=self._webhook_tolerance_seconds,
            now_epoch=int(now.timestamp()),
        )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationDomainError(
                "Webhook body must be valid UTF-8 JSON.",
                code="INVALID_WEBHOOK_PAYLOAD",
            ) from exc

        if not isinstance(payload, dict):
            raise ValidationDomainError(
                "Webhook payload must be a JSON object.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        stripe_event_id = payload.get("id")
        event_type = payload.get("type")
        data_section = payload.get("data")
        event_obj = data_section.get("object") if isinstance(data_section, dict) else None
        if (
            not isinstance(stripe_event_id, str)
            or not stripe_event_id
            or not isinstance(event_type, str)
            or not event_type
            or not isinstance(event_obj, dict)
        ):
            raise ValidationDomainError(
                "Webhook payload is missing required id, type, or data.object fields.",
                code="INVALID_WEBHOOK_PAYLOAD",
            )

        payload_hash = hashlib.sha256(raw_body).hexdigest()
        extracted = _extract_event_details(event_type, event_obj)

        pending_refund_info: tuple[UUID, str, Decimal] | None = None
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            await repo.try_insert_webhook_event(
                WebhookEventModel(
                    id=uuid4(),
                    stripe_event_id=stripe_event_id,
                    event_type=event_type,
                    payload_hash=payload_hash,
                    status=WebhookEventStatus.RECEIVED.value,
                    received_at=now,
                    processed_at=None,
                )
            )
            event_row = await repo.get_webhook_event_for_update(stripe_event_id)
            assert event_row is not None
            if event_row.payload_hash != payload_hash:
                raise ConflictError(
                    "Stripe event id was previously delivered with a different payload.",
                    code="WEBHOOK_PAYLOAD_MISMATCH",
                )
            if event_row.status == WebhookEventStatus.PROCESSED.value:
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="duplicate_ignored",
                    order_id=extracted.meta_order_id,
                )

            resolved_order_id = extracted.meta_order_id
            linked_payment: PaymentModel | None = None
            if extracted.payment_intent_id is not None:
                linked_payment = await repo.get_payment_by_stripe_intent_id(
                    extracted.payment_intent_id
                )
                if resolved_order_id is None and linked_payment is not None:
                    resolved_order_id = linked_payment.order_id
                elif (
                    resolved_order_id is not None
                    and linked_payment is not None
                    and linked_payment.order_id != resolved_order_id
                ):
                    raise ConflictError(
                        "PaymentIntent is bound to a different order than event metadata.",
                        code="PAYMENT_INTENT_MISMATCH",
                    )

            if resolved_order_id is None:
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="ignored_unmapped_order",
                )

            order = await repo.get_order_by_id(resolved_order_id, for_update=True)
            if order is None:
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="ignored_missing_order",
                    order_id=resolved_order_id,
                )

            existing_payment = await repo.get_payment_by_order_id(order.id, for_update=False)
            supported_event = event_type in (
                "payment_intent.succeeded",
                "payment_intent.payment_failed",
                "payment_intent.canceled",
                "payment_intent.processing",
                "payment_intent.requires_action",
                "charge.refunded",
            )
            if not supported_event:
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="ignored_event_type",
                    order_id=resolved_order_id,
                )

            validated_amount_eur = _validate_webhook_event_against_order(
                event_type=event_type,
                extracted=extracted,
                order=order,
                payment=existing_payment,
            )
            assert extracted.payment_intent_id is not None
            pi_id = extracted.payment_intent_id

            if event_type == "payment_intent.succeeded":
                confirm_outcome = await confirm_pending_order_payment(
                    repo,
                    order_id=resolved_order_id,
                    payment_intent_id=pi_id,
                    now=now,
                    history_reason=f"Confirmed via Stripe webhook {stripe_event_id}.",
                    amount_captured_eur=validated_amount_eur,
                )
                if confirm_outcome in ("CONFIRMED", "ALREADY_CONFIRMED"):
                    event_row.status = WebhookEventStatus.PROCESSED.value
                    event_row.processed_at = now
                    await uow.commit()
                    return StripeWebhookAckResponse(
                        event_id=stripe_event_id,
                        event_type=event_type,
                        outcome=(
                            "order_confirmed"
                            if confirm_outcome == "CONFIRMED"
                            else "already_confirmed"
                        ),
                        order_id=resolved_order_id,
                    )

                # confirm_outcome == "CANCELLED_RACE": prepare PENDING refund before leaving lock
                prep = await self._prepare_expiry_race_auto_refund_in_tx(
                    repo,
                    order_id=resolved_order_id,
                    payment_intent_id=pi_id,
                    captured_eur=validated_amount_eur,
                    now=now,
                )
                if prep is None:
                    event_row.status = WebhookEventStatus.PROCESSED.value
                    event_row.processed_at = now
                    await uow.commit()
                    return StripeWebhookAckResponse(
                        event_id=stripe_event_id,
                        event_type=event_type,
                        outcome="already_auto_refunded",
                        order_id=resolved_order_id,
                    )
                pending_refund_info = prep
                # Keep webhook_events status='RECEIVED' / processed_at=NULL across external refund
                await uow.commit()

            elif event_type in ("payment_intent.payment_failed", "payment_intent.canceled"):
                target_payment_status = (
                    PaymentStatus.FAILED
                    if event_type == "payment_intent.payment_failed"
                    else PaymentStatus.CANCELLED
                )
                released = await release_pending_order_holds(
                    repo,
                    order_id=resolved_order_id,
                    now=now,
                    target_reservation_status=StockReservationStatus.RELEASED,
                    target_payment_status=target_payment_status,
                    payment_intent_id=pi_id,
                    history_reason=(
                        f"Released holds after Stripe webhook {event_type} ({stripe_event_id})."
                    ),
                    audit_action="PAYMENT_WEBHOOK_RELEASED",
                )
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="holds_released" if released else "no_op_non_pending",
                    order_id=resolved_order_id,
                )

            elif event_type in ("payment_intent.processing", "payment_intent.requires_action"):
                target_status = (
                    PaymentStatus.AUTHORIZED.value
                    if event_type == "payment_intent.processing"
                    else PaymentStatus.REQUIRES_PAYMENT.value
                )
                await self._upsert_non_terminal_payment_in_tx(
                    repo,
                    order=order,
                    payment_intent_id=pi_id,
                    target_status=target_status,
                    now=now,
                    emit_action_required=(event_type == "payment_intent.requires_action"),
                )
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="payment_status_updated",
                    order_id=resolved_order_id,
                )

            elif event_type == "charge.refunded":
                payment = await repo.get_payment_by_order_id(resolved_order_id, for_update=True)
                if payment is not None:
                    refunded_eur = _cents_to_eur(extracted.refunded_amount_cents)
                    assert refunded_eur is not None
                    captured_floor = max(
                        payment.amount_captured,
                        validated_amount_eur if validated_amount_eur is not None else ZERO_EUR,
                    )
                    payment.amount_captured = captured_floor
                    new_refunded = min(captured_floor, max(payment.amount_refunded, refunded_eur))
                    payment.amount_refunded = quantize_eur(new_refunded)
                    if (
                        payment.amount_captured > ZERO_EUR
                        and payment.amount_refunded >= payment.amount_captured
                    ):
                        payment.status = PaymentStatus.REFUNDED.value
                    elif payment.amount_refunded > ZERO_EUR:
                        payment.status = PaymentStatus.PARTIALLY_REFUNDED.value
                    payment.updated_at = now

                    await self._reconcile_pending_refunds_on_charge_event(
                        repo,
                        order=order,
                        payment=payment,
                        extracted=extracted,
                        stripe_event_id=stripe_event_id,
                        now=now,
                    )
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=None,
                            actor_role=None,
                            action="STRIPE_CHARGE_REFUNDED_SYNC",
                            entity_type="order",
                            entity_id=order.id,
                            before_state=None,
                            after_state={
                                "payment_status": payment.status,
                                "amount_refunded": f"{payment.amount_refunded:.2f}",
                                "stripe_event_id": stripe_event_id,
                            },
                            created_at=now,
                        )
                    )
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="refund_synced",
                    order_id=resolved_order_id,
                )

        # Phase 2 & 3 for EXPIRY_RACE_AUTO_REFUND outside DB locks
        assert pending_refund_info is not None
        refund_order_id, refund_pi_id, refund_amount_eur = pending_refund_info
        await self._finish_pending_refund(
            order_id=refund_order_id,
            payment_intent_id=refund_pi_id,
            refund_amount_eur=refund_amount_eur,
            reason=_EXPIRY_RACE_REASON,
            idempotency_key=f"refund_expiry_{refund_order_id}",
            stripe_event_id=stripe_event_id,
        )
        return StripeWebhookAckResponse(
            event_id=stripe_event_id,
            event_type=event_type,
            outcome="expiry_race_auto_refunded",
            order_id=refund_order_id,
        )

    async def get_customer_order_payment_session(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
    ) -> OrderPaymentSessionResponse:
        """Retrieve a retryable Stripe PaymentIntent client_secret for an active order."""
        terminal_or_settled = (
            PaymentStatus.SUCCEEDED.value,
            PaymentStatus.FAILED.value,
            PaymentStatus.CANCELLED.value,
            PaymentStatus.PARTIALLY_REFUNDED.value,
            PaymentStatus.REFUNDED.value,
        )
        phase1_now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.status != OrderStatus.PENDING_PAYMENT.value:
                raise ConflictError(
                    "Payment retry is only available for orders awaiting payment.",
                    code="ORDER_NOT_PENDING_PAYMENT",
                )

            payment = await repo.get_payment_by_order_id(order.id)
            if (
                payment is None
                or not payment.stripe_payment_intent_id
                or payment.status in terminal_or_settled
            ):
                raise ConflictError(
                    "Order payment session is no longer usable for retry.",
                    code="PAYMENT_SESSION_UNUSABLE",
                )

            order_items = await repo.list_order_items(order.id)
            reservations = await repo.get_stock_reservations_for_order(order.id, for_update=False)
            _validate_order_reservations_active(
                order_items=order_items,
                reservations=reservations,
                now=phase1_now,
            )

            existing_pi_id = payment.stripe_payment_intent_id
            await uow.commit()

        # Phase 2: External Stripe retrieval outside DB transactions/locks
        snapshot = await self._gateway.retrieve_payment_intent(payment_intent_id=existing_pi_id)
        if snapshot is None:
            raise ConflictError(
                "Payment session is no longer available for retry.",
                code="PAYMENT_SESSION_UNUSABLE",
            )

        pi_status = snapshot.status.strip().lower()
        if pi_status in ("succeeded", "processing"):
            raise ConflictError(
                "Payment is already processing or completed; "
                "verify payment status to update your order.",
                code="PAYMENT_STATUS_CONVERGE_REQUIRED",
            )
        if (
            pi_status not in ("requires_payment_method", "requires_confirmation", "requires_action")
            or not snapshot.client_secret
            or not snapshot.client_secret.strip()
        ):
            raise ConflictError(
                "Payment session can no longer be retried.",
                code="PAYMENT_SESSION_UNUSABLE",
            )

        # Phase 3: Reopen UoW and revalidate ownership, order/PI state, and reservations
        phase3_now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                await uow.rollback()
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                await uow.rollback()
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.status != OrderStatus.PENDING_PAYMENT.value:
                await uow.rollback()
                raise ConflictError(
                    "Payment retry is only available for orders awaiting payment.",
                    code="ORDER_NOT_PENDING_PAYMENT",
                )

            # Acquire locks in global lock order:
            # orders -> stock_reservations (product_id ASC) -> payments
            reservations = await repo.get_stock_reservations_for_order(order.id, for_update=True)
            payment = await repo.get_payment_by_order_id(order.id, for_update=True)
            if (
                payment is None
                or payment.stripe_payment_intent_id != existing_pi_id
                or payment.status in terminal_or_settled
            ):
                await uow.rollback()
                raise ConflictError(
                    "Order payment session is no longer usable for retry.",
                    code="PAYMENT_SESSION_UNUSABLE",
                )

            if not _is_valid_snapshot_for_order(
                snapshot,
                order_id=order.id,
                total_amount=order.total_amount,
                expected_pi_id=existing_pi_id,
            ):
                await uow.rollback()
                raise ConflictError(
                    "Retrieved payment intent does not match expected order details.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )

            order_items = await repo.list_order_items(order.id)
            _validate_order_reservations_active(
                order_items=order_items,
                reservations=reservations,
                now=phase3_now,
            )

            confirmed_order_number = order.order_number
            confirmed_total = quantize_eur(order.total_amount)
            if pi_status == "requires_action":
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=(
                            f"payment_action_required:{order.id}:{snapshot.payment_intent_id}"
                        ),
                        payload={
                            "event": "PAYMENT_ACTION_REQUIRED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "payment_intent_id": snapshot.payment_intent_id,
                        },
                        next_retry_at=phase3_now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=phase3_now,
                    )
                )
            await uow.commit()

        return OrderPaymentSessionResponse(
            order_id=order_id,
            order_number=confirmed_order_number,
            payment_intent_id=snapshot.payment_intent_id,
            client_secret=snapshot.client_secret,
            stripe_status=pi_status,
            currency=snapshot.currency,
            amount_eur=confirmed_total,
        )

    async def sync_customer_order_payment(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        confirmed_history_reason: str = (
            "Confirmed succeeded PaymentIntent via customer payment sync."
        ),
        canceled_history_reason: str = (
            "Stripe PaymentIntent canceled; released holds via payment sync."
        ),
        canceled_audit_action: str = "ORDER_PAYMENT_SYNC_CANCELED",
    ) -> None:
        """Verify Stripe PaymentIntent state for a customer's order and converge idempotently.

        Phase 1: Read customer/order/payment without locks. Return early if non-PENDING_PAYMENT.
        Phase 2: Retrieve (or recover) PaymentIntent snapshot from Stripe outside DB locks.
        Phase 3: Reacquire order locks and revalidate order status, PaymentIntent linkage,
                 amounts, and reservations before applying state transitions.
        """
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.status != OrderStatus.PENDING_PAYMENT.value:
                await uow.commit()
                return

            payment = await repo.get_payment_by_order_id(order.id)
            order_number = order.order_number
            total_amount = order.total_amount
            existing_pi_id = payment.stripe_payment_intent_id if payment is not None else None
            await uow.commit()

        snapshot = await self._fetch_or_recover_intent(
            order_id=order_id,
            order_number=order_number,
            total_amount=total_amount,
            existing_pi_id=existing_pi_id,
        )
        if isinstance(snapshot, str) and snapshot != "REJECTED":
            raise ExternalServiceUnavailableError(
                "Unable to verify payment status with payment provider.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )

        if isinstance(snapshot, StripePaymentIntentSnapshot):
            if not _is_valid_snapshot_for_order(
                snapshot,
                order_id=order_id,
                total_amount=total_amount,
                expected_pi_id=existing_pi_id,
            ):
                raise ConflictError(
                    "Retrieved payment intent does not match expected order details.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )
            if snapshot.status.strip().lower() == "succeeded":
                expected_cents = to_stripe_cents(total_amount)
                received_cents = (
                    snapshot.amount_received_cents
                    if snapshot.amount_received_cents is not None
                    else snapshot.amount_cents
                )
                if received_cents != expected_cents:
                    raise ConflictError(
                        "Retrieved payment intent received amount does not match order total.",
                        code="PAYMENT_VERIFICATION_MISMATCH",
                    )

        current_now = self._now_fn()
        pending_refund: tuple[UUID, str, Decimal] | None = None
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                await uow.rollback()
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            payment = await repo.get_payment_by_order_id(order.id, for_update=False)
            reservations = await repo.get_stock_reservations_for_order(order.id, for_update=False)

            if existing_pi_id is not None and (
                payment is None or payment.stripe_payment_intent_id != existing_pi_id
            ):
                await uow.rollback()
                raise ConflictError(
                    "Order payment intent linkage changed during payment sync.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )

            locked_pi_id = payment.stripe_payment_intent_id if payment is not None else None
            if isinstance(
                snapshot, StripePaymentIntentSnapshot
            ) and not _is_valid_snapshot_for_order(
                snapshot,
                order_id=order.id,
                total_amount=order.total_amount,
                expected_pi_id=locked_pi_id,
            ):
                await uow.rollback()
                raise ConflictError(
                    "Retrieved payment intent does not match locked order state.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )

            if order.status != OrderStatus.PENDING_PAYMENT.value:
                if (
                    isinstance(snapshot, StripePaymentIntentSnapshot)
                    and snapshot.status.strip().lower() == "succeeded"
                ):
                    captured_eur = (
                        _cents_to_eur(snapshot.amount_received_cents)
                        if snapshot.amount_received_cents is not None
                        else _cents_to_eur(snapshot.amount_cents)
                    )
                    if order.status == OrderStatus.CANCELLED.value:
                        pending_refund = await self._prepare_expiry_race_auto_refund_in_tx(
                            repo,
                            order_id=order.id,
                            payment_intent_id=snapshot.payment_intent_id,
                            captured_eur=captured_eur,
                            now=current_now,
                        )
                        await uow.commit()
                    else:
                        await confirm_pending_order_payment(
                            repo,
                            order_id=order.id,
                            payment_intent_id=snapshot.payment_intent_id,
                            now=current_now,
                            history_reason=confirmed_history_reason,
                            amount_captured_eur=captured_eur,
                            client_secret=snapshot.client_secret,
                        )
                        await uow.commit()
                        return
                else:
                    await uow.commit()
                    return

            if pending_refund is None and order.status == OrderStatus.PENDING_PAYMENT.value:
                active_expiries = [
                    r.expires_at
                    for r in reservations
                    if r.status == StockReservationStatus.ACTIVE.value
                ]
                min_expires_at = min(active_expiries) if active_expiries else None

                if snapshot == "REJECTED":
                    await release_pending_order_holds(
                        repo,
                        order_id=order.id,
                        now=current_now,
                        target_reservation_status=StockReservationStatus.RELEASED,
                        target_payment_status=PaymentStatus.FAILED,
                        payment_intent_id=locked_pi_id,
                        history_reason=(
                            "Payment rejected during customer payment sync; released holds."
                        ),
                        audit_action="ORDER_PAYMENT_SYNC_REJECTED",
                    )
                    await uow.commit()
                    return

                if snapshot is None:
                    if min_expires_at is None or current_now >= min_expires_at:
                        await release_pending_order_holds(
                            repo,
                            order_id=order.id,
                            now=current_now,
                            target_reservation_status=StockReservationStatus.EXPIRED,
                            target_payment_status=PaymentStatus.CANCELLED,
                            payment_intent_id=locked_pi_id,
                            history_reason="Reservation expired without Stripe PaymentIntent.",
                            audit_action="ORDER_PAYMENT_SYNC_EXPIRED",
                        )
                    await uow.commit()
                    return

                assert isinstance(snapshot, StripePaymentIntentSnapshot)
                pi_status = snapshot.status.strip().lower()
                if pi_status == "succeeded":
                    if reservations and not active_expiries:
                        await uow.rollback()
                        raise ConflictError(
                            "Order stock reservations are no longer active.",
                            code="RESERVATION_NOT_ACTIVE",
                        )
                    if payment is not None and payment.status in (
                        PaymentStatus.FAILED.value,
                        PaymentStatus.CANCELLED.value,
                        PaymentStatus.PARTIALLY_REFUNDED.value,
                        PaymentStatus.REFUNDED.value,
                    ):
                        await uow.rollback()
                        raise ConflictError(
                            "Cannot confirm payment whose local payment record is already "
                            "terminal.",
                            code="INVALID_PAYMENT_STATE",
                        )
                    captured_eur = (
                        _cents_to_eur(snapshot.amount_received_cents)
                        if snapshot.amount_received_cents is not None
                        else _cents_to_eur(snapshot.amount_cents)
                    )
                    confirm_outcome = await confirm_pending_order_payment(
                        repo,
                        order_id=order.id,
                        payment_intent_id=snapshot.payment_intent_id,
                        now=current_now,
                        history_reason=confirmed_history_reason,
                        amount_captured_eur=captured_eur,
                        client_secret=snapshot.client_secret,
                    )
                    if confirm_outcome == "CANCELLED_RACE":
                        pending_refund = await self._prepare_expiry_race_auto_refund_in_tx(
                            repo,
                            order_id=order.id,
                            payment_intent_id=snapshot.payment_intent_id,
                            captured_eur=captured_eur,
                            now=current_now,
                        )
                    await uow.commit()
                    if pending_refund is None:
                        return
                elif pi_status in ("processing", "requires_capture"):
                    await self._upsert_non_terminal_payment_in_tx(
                        repo,
                        order=order,
                        payment_intent_id=snapshot.payment_intent_id,
                        target_status=PaymentStatus.AUTHORIZED.value,
                        now=current_now,
                    )
                    await uow.commit()
                    return
                elif pi_status == "canceled":
                    await release_pending_order_holds(
                        repo,
                        order_id=order.id,
                        now=current_now,
                        target_reservation_status=StockReservationStatus.RELEASED,
                        target_payment_status=PaymentStatus.CANCELLED,
                        payment_intent_id=snapshot.payment_intent_id,
                        history_reason=canceled_history_reason,
                        audit_action=canceled_audit_action,
                    )
                    await uow.commit()
                    return
                else:
                    await self._upsert_non_terminal_payment_in_tx(
                        repo,
                        order=order,
                        payment_intent_id=snapshot.payment_intent_id,
                        target_status=PaymentStatus.REQUIRES_PAYMENT.value,
                        now=current_now,
                    )
                    await uow.commit()
                    return

        if pending_refund is not None:
            r_order_id, r_pi_id, r_amount = pending_refund
            await self._finish_pending_refund(
                order_id=r_order_id,
                payment_intent_id=r_pi_id,
                refund_amount_eur=r_amount,
                reason=_EXPIRY_RACE_REASON,
                idempotency_key=f"refund_expiry_{r_order_id}",
                stripe_event_id=None,
            )

    async def simulate_local_order_payment(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        outcome: Literal["succeeded", "canceled"],
        app_env: str,
        simulation_enabled: bool,
    ) -> None:
        """Execute an explicit APP_ENV='local' simulated payment through standard lifecycle."""
        if app_env != "local" or not simulation_enabled:
            raise NotFoundError(
                "Local payment simulation is not enabled.",
                code="SIMULATION_DISABLED",
            )
        if not isinstance(self._gateway, LocalSimulatedPaymentGateway):
            raise ConflictError(
                "Local payment simulation requires LocalSimulatedPaymentGateway.",
                code="SIMULATION_REQUIRES_LOCAL_GATEWAY",
            )

        now = self._now_fn()
        should_sync = False
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            payment = await repo.get_payment_by_order_id(order.id, for_update=True)
            if payment is None:
                await uow.rollback()
                raise ConflictError(
                    "Order does not have an initialized simulated PaymentIntent.",
                    code="INVALID_PAYMENT_STATE",
                )
            pi_id = payment.stripe_payment_intent_id
            if not pi_id.startswith("pi_sim_"):
                await uow.rollback()
                raise ConflictError(
                    "Only local simulated PaymentIntents can be simulated.",
                    code="INVALID_SIMULATED_PAYMENT_INTENT",
                )
            if payment.currency.upper() != "EUR":
                await uow.rollback()
                raise ConflictError(
                    "Order payment currency must be EUR for simulation.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )

            existing_sim = await repo.get_simulated_payment_intent(pi_id, for_update=True)
            previous_sim_status = existing_sim.status if existing_sim is not None else None

            if order.status == OrderStatus.PENDING_PAYMENT.value:
                if outcome == "succeeded":
                    reservations = await repo.get_stock_reservations_for_order(
                        order.id, for_update=True
                    )
                    active_reservations = [
                        r for r in reservations if r.status == StockReservationStatus.ACTIVE.value
                    ]
                    if not reservations or not active_reservations:
                        await uow.rollback()
                        raise ConflictError(
                            "Order stock reservations are no longer active.",
                            code="RESERVATION_NOT_ACTIVE",
                        )
                    if any(now >= r.expires_at for r in active_reservations):
                        await self._gateway.simulate_payment_outcome(
                            payment_intent_id=pi_id,
                            order_id=order.id,
                            amount_cents=to_stripe_cents(order.total_amount),
                            currency=payment.currency,
                            outcome="canceled",
                            repo=repo,
                        )
                        await release_pending_order_holds(
                            repo,
                            order_id=order.id,
                            now=now,
                            target_reservation_status=StockReservationStatus.EXPIRED,
                            target_payment_status=PaymentStatus.CANCELLED,
                            payment_intent_id=pi_id,
                            history_reason=(
                                "Reservation expired before simulated payment confirmation; "
                                "holds released."
                            ),
                            audit_action="ORDER_LOCAL_SIMULATION_EXPIRED",
                        )
                        await uow.commit()
                        raise ConflictError(
                            "Order reservation expired before payment completed; "
                            "stock and slot holds have been released.",
                            code="RESERVATION_EXPIRED",
                        )
                should_sync = True
            elif (
                order.status == OrderStatus.CONFIRMED.value
                and outcome == "succeeded"
                and payment.status
                in (
                    PaymentStatus.SUCCEEDED.value,
                    PaymentStatus.PARTIALLY_REFUNDED.value,
                    PaymentStatus.REFUNDED.value,
                )
                and previous_sim_status == "succeeded"
            ) or (
                order.status == OrderStatus.CANCELLED.value
                and outcome == "canceled"
                and payment.status == PaymentStatus.CANCELLED.value
                and previous_sim_status == "canceled"
            ):
                should_sync = False
            else:
                order_status = order.status
                await uow.rollback()
                raise ConflictError(
                    f"Order in status '{order_status}' cannot be simulated with '{outcome}'.",
                    code="INVALID_ORDER_STATE_TRANSITION",
                )

            await self._gateway.simulate_payment_outcome(
                payment_intent_id=pi_id,
                order_id=order.id,
                amount_cents=to_stripe_cents(order.total_amount),
                currency=payment.currency,
                outcome=outcome,
                repo=repo,
            )
            if previous_sim_status != outcome:
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=user_id,
                        actor_role="CUSTOMER",
                        action="LOCAL_SIMULATED_PAYMENT_EXECUTED",
                        entity_type="order",
                        entity_id=order.id,
                        before_state={
                            "status": order.status,
                            "payment_intent_id": pi_id,
                            "simulated_intent_status": previous_sim_status,
                        },
                        after_state={
                            "payment_intent_id": pi_id,
                            "simulated_outcome": outcome,
                            "payment_mode": "LOCAL_SIMULATED",
                        },
                        created_at=now,
                    )
                )
            await uow.commit()

        if should_sync:
            await self.sync_customer_order_payment(
                user_id=user_id,
                order_id=order_id,
                confirmed_history_reason="Confirmed simulated payment (LOCAL_SIMULATED).",
                canceled_history_reason=(
                    "Canceled simulated payment (LOCAL_SIMULATED); holds released."
                ),
                canceled_audit_action="ORDER_PAYMENT_SIMULATED_CANCELED",
            )

    async def recover_stale_payments(
        self,
        *,
        stale_after: timedelta = timedelta(minutes=2),
        limit: int = 50,
    ) -> StalePaymentRecoverySummary:
        """Scan PENDING_PAYMENT orders and stuck PENDING refunds; reconcile with Stripe."""
        now = self._now_fn()
        stale_created_before = now - stale_after
        stale_refund_before = now - timedelta(minutes=1)
        refund_lease_owner = f"recovery:{uuid4()}"
        refund_lease_expires_at = now + timedelta(minutes=2)
        summary = StalePaymentRecoverySummary()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            candidates = await repo.list_stale_pending_order_candidates(
                stale_created_before=stale_created_before,
                now=now,
                limit=limit,
            )
            pending_refunds = await repo.claim_pending_refund_candidates(
                stale_before=stale_refund_before,
                now=now,
                lease_owner=refund_lease_owner,
                lease_expires_at=refund_lease_expires_at,
                limit=limit,
            )
            cleaned = await repo.cleanup_expired_idempotency_keys(now)
            await uow.commit()

        summary.scanned = len(candidates)
        summary.cleaned_idempotency_keys = cleaned

        for order_id, order_number, total_amount, existing_pi_id, min_expires_at in candidates:
            snapshot = await self._fetch_or_recover_intent(
                order_id=order_id,
                order_number=order_number,
                total_amount=total_amount,
                existing_pi_id=existing_pi_id,
            )
            if isinstance(snapshot, str):
                if snapshot == "REJECTED":
                    if await self._release_with_uow(
                        order_id=order_id,
                        target_reservation_status=StockReservationStatus.RELEASED,
                        target_payment_status=PaymentStatus.FAILED,
                        payment_intent_id=existing_pi_id,
                        history_reason="Payment rejected during stale recovery; released holds.",
                        audit_action="RECOVER_STALE_PAYMENT_REJECTED",
                    ):
                        summary.expired_released += 1
                else:
                    summary.preserved_uncertain += 1
                continue

            if snapshot is None:
                if min_expires_at is None or self._now_fn() >= min_expires_at:
                    if await self._release_with_uow(
                        order_id=order_id,
                        target_reservation_status=StockReservationStatus.EXPIRED,
                        target_payment_status=PaymentStatus.CANCELLED,
                        payment_intent_id=existing_pi_id,
                        history_reason="Reservation expired without Stripe PaymentIntent.",
                        audit_action="RECOVER_STALE_PAYMENT_EXPIRED",
                    ):
                        summary.expired_released += 1
                else:
                    summary.preserved_unexpired += 1
                continue

            if not _is_valid_snapshot_for_order(
                snapshot,
                order_id=order_id,
                total_amount=total_amount,
                expected_pi_id=existing_pi_id,
            ):
                summary.preserved_uncertain += 1
                continue

            pi_status = snapshot.status.strip().lower()
            if pi_status == "succeeded":
                outcome = await self._confirm_or_refund_recovered_success(
                    order_id=order_id,
                    snapshot=snapshot,
                )
                if outcome == "CONFIRMED":
                    summary.confirmed += 1
                elif outcome == "AUTO_REFUNDED":
                    summary.auto_refunded += 1
                continue

            if pi_status in ("processing", "requires_capture"):
                await self._backfill_non_terminal_payment(
                    order_id=order_id,
                    payment_intent_id=snapshot.payment_intent_id,
                    target_status=PaymentStatus.AUTHORIZED.value,
                )
                summary.preserved_uncertain += 1
                continue

            if pi_status == "canceled":
                if await self._release_with_uow(
                    order_id=order_id,
                    target_reservation_status=StockReservationStatus.EXPIRED,
                    target_payment_status=PaymentStatus.CANCELLED,
                    payment_intent_id=snapshot.payment_intent_id,
                    history_reason="Stripe PaymentIntent already canceled; expired holds released.",
                    audit_action="RECOVER_STALE_PAYMENT_CANCELED",
                ):
                    summary.expired_released += 1
                continue

            # Active awaiting customer payment (requires_payment_method / action / confirmation)
            current_now = self._now_fn()
            if min_expires_at is not None and current_now < min_expires_at:
                await self._backfill_non_terminal_payment(
                    order_id=order_id,
                    payment_intent_id=snapshot.payment_intent_id,
                    target_status=PaymentStatus.REQUIRES_PAYMENT.value,
                )
                summary.preserved_unexpired += 1
                continue

            # Expired hold: MUST confirm cancellation on Stripe before releasing stock/slot/promo
            try:
                cancel_snapshot = await self._gateway.cancel_payment_intent(
                    payment_intent_id=snapshot.payment_intent_id,
                    idempotency_key=f"pi_cancel_{order_id}",
                )
            except (ExternalServiceUnavailableError, TimeoutError, OSError):
                summary.preserved_uncertain += 1
                continue

            if not _is_valid_snapshot_for_order(
                cancel_snapshot,
                order_id=order_id,
                total_amount=total_amount,
                expected_pi_id=snapshot.payment_intent_id,
            ):
                summary.preserved_uncertain += 1
                continue

            cancel_status = cancel_snapshot.status.strip().lower()
            if cancel_status == "succeeded":
                outcome = await self._confirm_or_refund_recovered_success(
                    order_id=order_id,
                    snapshot=cancel_snapshot,
                )
                if outcome == "CONFIRMED":
                    summary.confirmed += 1
                elif outcome == "AUTO_REFUNDED":
                    summary.auto_refunded += 1
            elif cancel_status == "canceled":
                if await self._release_with_uow(
                    order_id=order_id,
                    target_reservation_status=StockReservationStatus.EXPIRED,
                    target_payment_status=PaymentStatus.CANCELLED,
                    payment_intent_id=cancel_snapshot.payment_intent_id,
                    history_reason=(
                        "Reservation expired and PaymentIntent canceled; released holds."
                    ),
                    audit_action="RECOVER_STALE_PAYMENT_EXPIRED",
                ):
                    summary.expired_released += 1
            else:
                summary.preserved_uncertain += 1

        # Reconcile stuck PENDING refunds whose Stripe outcome is pending or uncertain
        for (
            refund_id,
            r_order_id,
            r_pi_id,
            r_amount,
            r_reason,
            r_stripe_refund_id,
        ) in pending_refunds:
            idem_key = (
                f"refund_expiry_{r_order_id}"
                if r_reason == _EXPIRY_RACE_REASON
                else f"refund_{refund_id}"
            )
            try:
                reconciled = await self._finish_pending_refund(
                    order_id=r_order_id,
                    payment_intent_id=r_pi_id,
                    refund_amount_eur=r_amount,
                    reason=r_reason,
                    idempotency_key=idem_key,
                    stripe_event_id=None,
                    refund_id=refund_id,
                    stored_stripe_refund_id=r_stripe_refund_id,
                )
                if reconciled:
                    summary.reconciled_pending_refunds += 1
            except ValidationDomainError as exc:
                failed_stripe_refund_id: str | None = None
                if exc.details and isinstance(exc.details[0], dict):
                    raw_rid = exc.details[0].get("stripe_refund_id")
                    if isinstance(raw_rid, str) and raw_rid:
                        failed_stripe_refund_id = raw_rid
                if await self._mark_refund_failed(
                    order_id=r_order_id,
                    refund_id=refund_id,
                    error_message=exc.message,
                    stripe_refund_id=failed_stripe_refund_id,
                ):
                    summary.failed_pending_refunds += 1
            except (ExternalServiceUnavailableError, TimeoutError, OSError):
                async with self._uow_factory() as release_uow:
                    release_repo = self._repo_factory(release_uow.session)
                    await release_repo.release_pending_refund_lease(
                        refund_id=refund_id,
                        lease_owner=refund_lease_owner,
                    )
                    await release_uow.commit()
                summary.preserved_uncertain += 1

        return summary

    async def _fetch_or_recover_intent(
        self,
        *,
        order_id: UUID,
        order_number: str,
        total_amount: Decimal,
        existing_pi_id: str | None,
    ) -> StripePaymentIntentSnapshot | str | None:
        try:
            if existing_pi_id is not None:
                return await self._gateway.retrieve_payment_intent(payment_intent_id=existing_pi_id)
            init_res = await self._gateway.initiate_payment(
                order_id=order_id,
                order_number=order_number,
                amount_eur=total_amount,
                amount_cents=to_stripe_cents(total_amount),
                currency="EUR",
                idempotency_key=f"pi_create_{order_id}",
            )
        except PaymentRejectedError:
            return "REJECTED"
        except (ExternalServiceUnavailableError, TimeoutError, OSError):
            return "UNCERTAIN"

        status_map = {
            PaymentStatus.SUCCEEDED: "succeeded",
            PaymentStatus.AUTHORIZED: "processing",
            PaymentStatus.CANCELLED: "canceled",
            PaymentStatus.REQUIRES_PAYMENT: "requires_payment_method",
        }
        expected_cents = to_stripe_cents(total_amount)
        return StripePaymentIntentSnapshot(
            payment_intent_id=init_res.payment_intent_id,
            status=status_map.get(init_res.payment_status, "requires_payment_method"),
            amount_cents=expected_cents,
            currency="EUR",
            client_secret=init_res.client_secret,
            order_id_metadata=str(order_id),
            amount_received_cents=(
                expected_cents if init_res.payment_status == PaymentStatus.SUCCEEDED else None
            ),
        )

    async def _confirm_or_refund_recovered_success(
        self,
        *,
        order_id: UUID,
        snapshot: StripePaymentIntentSnapshot,
        history_reason: str = "Confirmed succeeded PaymentIntent via RECOVER_STALE_PAYMENTS.",
    ) -> str:
        now = self._now_fn()
        captured_eur = (
            _cents_to_eur(snapshot.amount_received_cents)
            if snapshot.amount_received_cents is not None
            else _cents_to_eur(snapshot.amount_cents)
        )
        pending_refund: tuple[UUID, str, Decimal] | None = None

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            try:
                outcome = await confirm_pending_order_payment(
                    repo,
                    order_id=order_id,
                    payment_intent_id=snapshot.payment_intent_id,
                    now=now,
                    history_reason=history_reason,
                    amount_captured_eur=captured_eur,
                    client_secret=snapshot.client_secret,
                )
            except (ConflictError, ValidationDomainError):
                await uow.rollback()
                return "NO_OP"

            if outcome == "CONFIRMED":
                await uow.commit()
                return "CONFIRMED"
            if outcome != "CANCELLED_RACE":
                await uow.commit()
                return "NO_OP"

            pending_refund = await self._prepare_expiry_race_auto_refund_in_tx(
                repo,
                order_id=order_id,
                payment_intent_id=snapshot.payment_intent_id,
                captured_eur=captured_eur,
                now=now,
            )
            await uow.commit()

        if pending_refund is None:
            return "NO_OP"
        r_order_id, r_pi_id, r_amount = pending_refund
        refunded = await self._finish_pending_refund(
            order_id=r_order_id,
            payment_intent_id=r_pi_id,
            refund_amount_eur=r_amount,
            reason=_EXPIRY_RACE_REASON,
            idempotency_key=f"refund_expiry_{r_order_id}",
            stripe_event_id=None,
        )
        return "AUTO_REFUNDED" if refunded else "NO_OP"

    async def _release_with_uow(
        self,
        *,
        order_id: UUID,
        target_reservation_status: StockReservationStatus,
        target_payment_status: PaymentStatus,
        payment_intent_id: str | None,
        history_reason: str,
        audit_action: str,
    ) -> bool:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            released = await release_pending_order_holds(
                repo,
                order_id=order_id,
                now=now,
                target_reservation_status=target_reservation_status,
                target_payment_status=target_payment_status,
                payment_intent_id=payment_intent_id,
                history_reason=history_reason,
                audit_action=audit_action,
            )
            await uow.commit()
            return released

    async def _backfill_non_terminal_payment(
        self,
        *,
        order_id: UUID,
        payment_intent_id: str,
        target_status: str,
    ) -> None:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is not None:
                await self._upsert_non_terminal_payment_in_tx(
                    repo,
                    order=order,
                    payment_intent_id=payment_intent_id,
                    target_status=target_status,
                    now=now,
                )
            await uow.commit()

    async def _upsert_non_terminal_payment_in_tx(
        self,
        repo: PaymentWebhookRepository,
        *,
        order: OrderModel,
        payment_intent_id: str,
        target_status: str,
        now: datetime,
        emit_action_required: bool = False,
    ) -> None:
        if order.status != OrderStatus.PENDING_PAYMENT.value:
            return
        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is None:
            await repo.add_payment(
                PaymentModel(
                    id=uuid4(),
                    order_id=order.id,
                    stripe_payment_intent_id=payment_intent_id,
                    status=target_status,
                    amount_authorized=order.total_amount,
                    amount_captured=ZERO_EUR,
                    amount_refunded=ZERO_EUR,
                    currency="EUR",
                    created_at=now,
                    updated_at=now,
                )
            )
            if emit_action_required:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"payment_action_required:{order.id}:{payment_intent_id}",
                        payload={
                            "event": "PAYMENT_ACTION_REQUIRED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "payment_intent_id": payment_intent_id,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
        elif payment.status not in _TERMINAL_OR_SETTLED_PAYMENT_STATUSES:
            if payment.stripe_payment_intent_id != payment_intent_id:
                raise ConflictError(
                    "Webhook PaymentIntent ID does not match stored order payment.",
                    code="PAYMENT_INTENT_MISMATCH",
                )
            payment.status = target_status
            payment.updated_at = now
            if emit_action_required:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"payment_action_required:{order.id}:{payment_intent_id}",
                        payload={
                            "event": "PAYMENT_ACTION_REQUIRED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "payment_intent_id": payment_intent_id,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )

    async def _reconcile_pending_refunds_on_charge_event(
        self,
        repo: PaymentWebhookRepository,
        *,
        order: OrderModel,
        payment: PaymentModel,
        extracted: _ExtractedStripeEvent,
        stripe_event_id: str,
        now: datetime,
    ) -> None:
        refunds = await repo.list_refunds_for_order(order.id, for_update=True)
        bound_refund_ids: set[str] = {
            r.stripe_refund_id
            for r in refunds
            if r.stripe_refund_id is not None and r.status == RefundStatus.SUCCEEDED.value
        }

        for entry in refunds:
            if entry.status != RefundStatus.PENDING.value:
                continue

            expected_cents = to_stripe_cents(entry.amount)
            expected_idem_key = (
                f"refund_expiry_{order.id}"
                if entry.reason == _EXPIRY_RACE_REASON
                else f"refund_{entry.id}"
            )

            # Match strictly by stored stripe_refund_id OR (PaymentIntent + idempotency_key)
            if entry.stripe_refund_id is not None:
                id_matches = [
                    r for r in extracted.refunds if r.stripe_refund_id == entry.stripe_refund_id
                ]
                if len(id_matches) != 1:
                    continue
                matched = id_matches[0]
                if matched.status in ("failed", "canceled"):
                    entry.status = RefundStatus.FAILED.value
                    entry.locked_by = None
                    entry.lease_expires_at = None
                    continue
            else:
                idem_matches = [
                    r
                    for r in extracted.refunds
                    if r.stripe_refund_id not in bound_refund_ids
                    and r.idempotency_key == expected_idem_key
                    and (r.system_reason is None or r.system_reason == entry.reason)
                    and r.payment_intent_id in (None, payment.stripe_payment_intent_id)
                ]
                if len(idem_matches) != 1:
                    continue
                matched = idem_matches[0]
                if matched.status in ("failed", "canceled"):
                    if matched.stripe_refund_id and entry.stripe_refund_id is None:
                        entry.stripe_refund_id = matched.stripe_refund_id
                    entry.status = RefundStatus.FAILED.value
                    entry.locked_by = None
                    entry.lease_expires_at = None
                    continue

            # Must be succeeded, EUR, exact amount match, and covered by cumulative refunded total
            if (
                matched.status != "succeeded"
                or matched.currency not in (None, "EUR")
                or matched.amount_cents != expected_cents
                or payment.amount_refunded < entry.amount
            ):
                continue

            bound_refund_ids.add(matched.stripe_refund_id)
            entry.stripe_refund_id = matched.stripe_refund_id
            entry.status = RefundStatus.SUCCEEDED.value
            entry.locked_by = None
            entry.lease_expires_at = None

            tx_session = getattr(repo, "_session", None)
            if isinstance(tx_session, AsyncSession):
                from app.modules.loyalty.service import reverse_earned_points_on_refund_in_tx

                await reverse_earned_points_on_refund_in_tx(
                    tx_session,
                    order=order,
                    refund=entry,
                    now=now,
                )

            synced_req_id = await repo.sync_refund_request_on_refund_succeeded(
                refund_id=entry.id,
                now=now,
            )
            if synced_req_id is not None:
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=None,
                        actor_role=None,
                        action="REFUND_REQUEST_REFUNDED_RECONCILED",
                        entity_type="refund_request",
                        entity_id=synced_req_id,
                        before_state={"status": "APPROVED"},
                        after_state={
                            "status": "REFUNDED",
                            "refund_id": str(entry.id),
                            "stripe_refund_id": matched.stripe_refund_id,
                        },
                        created_at=now,
                    )
                )
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"refund_request_completed:{synced_req_id}",
                        payload={
                            "event": "REFUND_REQUEST_COMPLETED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "refund_amount": f"{entry.amount:.2f}",
                            "stripe_refund_id": matched.stripe_refund_id,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            elif entry.reason not in (_EXPIRY_RACE_REASON, "ORDER_CANCELLED", "PICKING_ADJUSTMENT"):
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"manual_refund:{entry.id}",
                        payload={
                            "event": "ORDER_MANUAL_REFUND",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "refund_amount": f"{entry.amount:.2f}",
                            "stripe_refund_id": matched.stripe_refund_id,
                            "reason": entry.reason,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )

            await self._enqueue_refund_success_email_in_tx(
                repo,
                order=order,
                refund=entry,
                stripe_refund_id=matched.stripe_refund_id or stripe_event_id,
                now=now,
            )

    async def _prepare_expiry_race_auto_refund_in_tx(
        self,
        repo: PaymentWebhookRepository,
        *,
        order_id: UUID,
        payment_intent_id: str,
        captured_eur: Decimal | None,
        now: datetime,
    ) -> tuple[UUID, str, Decimal] | None:
        order = await repo.get_order_by_id(order_id, for_update=True)
        if order is None:
            return None
        refund_amount = quantize_eur(
            captured_eur
            if captured_eur is not None and captured_eur > ZERO_EUR
            else order.total_amount
        )
        if refund_amount != quantize_eur(order.total_amount):
            raise ValidationDomainError(
                "Captured refund amount does not match order total.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )
        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        if payment is None:
            payment = await repo.add_payment(
                PaymentModel(
                    id=uuid4(),
                    order_id=order.id,
                    stripe_payment_intent_id=payment_intent_id,
                    status=PaymentStatus.SUCCEEDED.value,
                    amount_authorized=order.total_amount,
                    amount_captured=refund_amount,
                    amount_refunded=ZERO_EUR,
                    currency="EUR",
                    created_at=now,
                    updated_at=now,
                )
            )
            await repo.flush()
        else:
            if payment.stripe_payment_intent_id != payment_intent_id:
                raise ConflictError(
                    "PaymentIntent ID does not match stored order payment.",
                    code="PAYMENT_INTENT_MISMATCH",
                )
            payment.amount_captured = max(payment.amount_captured, refund_amount)
            if payment.status not in (
                PaymentStatus.PARTIALLY_REFUNDED.value,
                PaymentStatus.REFUNDED.value,
            ):
                payment.status = PaymentStatus.SUCCEEDED.value
            payment.updated_at = now

        existing_refunds = await repo.list_refunds_for_order(order.id, for_update=True)
        for existing in existing_refunds:
            if existing.reason == _EXPIRY_RACE_REASON:
                if existing.status == RefundStatus.SUCCEEDED.value:
                    return None
                if existing.status == RefundStatus.PENDING.value:
                    return (order.id, payment_intent_id, existing.amount)

        await repo.add_refund(
            RefundModel(
                id=uuid4(),
                payment_id=payment.id,
                order_id=order.id,
                stripe_refund_id=None,
                amount=refund_amount,
                reason=_EXPIRY_RACE_REASON,
                status=RefundStatus.PENDING.value,
                initiated_by_user_id=None,
                created_at=now,
            )
        )
        return (order.id, payment_intent_id, refund_amount)

    async def _resolve_pending_refund_result(
        self,
        *,
        payment_intent_id: str,
        refund_amount_eur: Decimal,
        reason: str,
        idempotency_key: str,
        stored_stripe_refund_id: str | None,
    ) -> StripeRefundResult:
        if stored_stripe_refund_id is not None:
            retrieved = await self._gateway.retrieve_refund(refund_id=stored_stripe_refund_id)
            if retrieved is None:
                raise ExternalServiceUnavailableError(
                    "Stored Stripe refund could not be retrieved.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            if retrieved.currency.upper() != "EUR" or retrieved.payment_intent_id not in (
                None,
                payment_intent_id,
            ):
                raise ExternalServiceUnavailableError(
                    "Retrieved Stripe refund metadata does not match expected PaymentIntent.",
                    code="REFUND_VERIFICATION_MISMATCH",
                )
            return StripeRefundResult(
                stripe_refund_id=retrieved.stripe_refund_id,
                status=retrieved.status,
                amount_cents=retrieved.amount_cents,
            )

        existing = await self._gateway.find_refund_by_idempotency_key(
            payment_intent_id=payment_intent_id,
            idempotency_key=idempotency_key,
        )
        if existing is not None:
            if existing.currency.upper() != "EUR" or existing.payment_intent_id not in (
                None,
                payment_intent_id,
            ):
                raise ExternalServiceUnavailableError(
                    "Matched Stripe refund metadata does not match expected PaymentIntent.",
                    code="REFUND_VERIFICATION_MISMATCH",
                )
            return StripeRefundResult(
                stripe_refund_id=existing.stripe_refund_id,
                status=existing.status,
                amount_cents=existing.amount_cents,
            )

        return await self._gateway.create_refund(
            payment_intent_id=payment_intent_id,
            amount_cents=to_stripe_cents(refund_amount_eur),
            reason=reason,
            idempotency_key=idempotency_key,
        )

    async def _enqueue_refund_success_email_in_tx(
        self,
        repo: PaymentWebhookRepository,
        *,
        order: OrderModel,
        refund: RefundModel,
        stripe_refund_id: str,
        now: datetime,
    ) -> None:
        reason = refund.reason
        refund_amount_eur = quantize_eur(refund.amount)
        if reason == _EXPIRY_RACE_REASON:
            dedupe_key = f"expiry_auto_refund:{order.id}"
            payload: dict[str, Any] = {
                "event": _EXPIRY_RACE_REASON,
                "order_id": str(order.id),
                "order_number": order.order_number,
                "customer_id": str(order.customer_id),
                "refund_amount": f"{refund_amount_eur:.2f}",
                "stripe_refund_id": stripe_refund_id,
            }
        elif reason in ("CUSTOMER_SELF_CANCEL", "STORE_CANCEL"):
            dedupe_key = f"order_cancelled:{order.id}"
            payload = {
                "event": "ORDER_CANCELLED",
                "order_id": str(order.id),
                "order_number": order.order_number,
                "customer_id": str(order.customer_id),
                "refund_amount": f"{refund_amount_eur:.2f}",
                "stripe_refund_id": stripe_refund_id,
            }
        elif reason == "PICKING_ADJUSTMENT":
            dedupe_key = f"picking_adjustment_refund:{order.id}"
            payload = {
                "event": "ORDER_ADJUSTMENT_REFUND",
                "order_id": str(order.id),
                "order_number": order.order_number,
                "customer_id": str(order.customer_id),
                "refund_amount": f"{refund_amount_eur:.2f}",
                "stripe_refund_id": stripe_refund_id,
            }
        elif refund.initiated_by_user_id is not None:
            dedupe_key = f"manual_refund:{refund.id}"
            payload = {
                "event": "ORDER_MANUAL_REFUND",
                "order_id": str(order.id),
                "order_number": order.order_number,
                "customer_id": str(order.customer_id),
                "refund_amount": f"{refund_amount_eur:.2f}",
                "stripe_refund_id": stripe_refund_id,
                "reason": reason,
            }
        else:
            return

        await repo.enqueue_outbox_job_idempotent(
            OutboxJobModel(
                id=uuid4(),
                job_type="SEND_EMAIL",
                dedupe_key=dedupe_key,
                payload=payload,
                next_retry_at=now,
                status="PENDING",
                attempts=0,
                max_attempts=5,
                created_at=now,
            )
        )

    async def _finish_pending_refund(
        self,
        *,
        order_id: UUID,
        payment_intent_id: str,
        refund_amount_eur: Decimal,
        reason: str,
        idempotency_key: str,
        stripe_event_id: str | None,
        refund_id: UUID | None = None,
        stored_stripe_refund_id: str | None = None,
    ) -> bool:
        refund_result = await self._resolve_pending_refund_result(
            payment_intent_id=payment_intent_id,
            refund_amount_eur=refund_amount_eur,
            reason=reason,
            idempotency_key=idempotency_key,
            stored_stripe_refund_id=stored_stripe_refund_id,
        )
        classification = classify_stripe_refund_result(
            refund_result,
            expected_amount_eur=refund_amount_eur,
        )
        if classification == "FAILED":
            raise PaymentRejectedError(
                f"Stripe refund returned terminal status '{refund_result.status}'.",
                code="REFUND_REJECTED",
                details=(
                    [{"stripe_refund_id": refund_result.stripe_refund_id}]
                    if refund_result.stripe_refund_id
                    else None
                ),
            )

        now = self._now_fn()
        transitioned = False
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            payment = await repo.get_payment_by_order_id(order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(order_id, for_update=True)

            target_refund: RefundModel | None = None
            for entry in refunds:
                if refund_id is not None and entry.id == refund_id:
                    target_refund = entry
                    break
                if (
                    refund_id is None
                    and entry.reason == reason
                    and entry.status != RefundStatus.FAILED.value
                ):
                    target_refund = entry
                    break

            if classification == "AMOUNT_MISMATCH":
                if target_refund is not None and target_refund.status == RefundStatus.PENDING.value:
                    if refund_result.stripe_refund_id and target_refund.stripe_refund_id is None:
                        target_refund.stripe_refund_id = refund_result.stripe_refund_id
                    target_refund.locked_by = "quarantine:amount_mismatch"
                    target_refund.lease_expires_at = None
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=None,
                                actor_role=None,
                                action="STRIPE_REFUND_AMOUNT_MISMATCH",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={
                                    "expected_amount_cents": to_stripe_cents(refund_amount_eur),
                                },
                                after_state={
                                    "refund_id": str(target_refund.id),
                                    "stripe_refund_id": refund_result.stripe_refund_id,
                                    "returned_amount_cents": refund_result.amount_cents,
                                    "provider_status": refund_result.status,
                                },
                                created_at=now,
                            )
                        )
                await uow.commit()
                raise ExternalServiceUnavailableError(
                    "Stripe refund amount did not match expected pending amount.",
                    code="REFUND_AMOUNT_MISMATCH",
                )

            if classification == "PENDING":
                if target_refund is not None and target_refund.status == RefundStatus.PENDING.value:
                    if refund_result.stripe_refund_id:
                        target_refund.stripe_refund_id = refund_result.stripe_refund_id
                    target_refund.locked_by = None
                    target_refund.lease_expires_at = None
                await uow.commit()
                return False

            if target_refund is not None and target_refund.status == RefundStatus.PENDING.value:
                target_refund.stripe_refund_id = refund_result.stripe_refund_id
                target_refund.status = RefundStatus.SUCCEEDED.value
                target_refund.locked_by = None
                target_refund.lease_expires_at = None
                transitioned = True

                if payment is not None:
                    recompute_payment_refund_totals(payment, refunds, now=now)

                if order is not None:
                    tx_session = getattr(repo, "_session", None)
                    if isinstance(tx_session, AsyncSession):
                        from app.modules.loyalty.service import (
                            reverse_earned_points_on_refund_in_tx,
                        )

                        await reverse_earned_points_on_refund_in_tx(
                            tx_session,
                            order=order,
                            refund=target_refund,
                            now=now,
                        )

                synced_req_id = await repo.sync_refund_request_on_refund_succeeded(
                    refund_id=target_refund.id,
                    now=now,
                )
                if synced_req_id is not None:
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=None,
                            actor_role=None,
                            action="REFUND_REQUEST_REFUNDED_RECONCILED",
                            entity_type="refund_request",
                            entity_id=synced_req_id,
                            before_state={"status": "APPROVED"},
                            after_state={
                                "status": "REFUNDED",
                                "refund_id": str(target_refund.id),
                                "stripe_refund_id": refund_result.stripe_refund_id,
                            },
                            created_at=now,
                        )
                    )
                    if order is not None:
                        await repo.enqueue_outbox_job_idempotent(
                            OutboxJobModel(
                                id=uuid4(),
                                job_type="SEND_EMAIL",
                                dedupe_key=f"refund_request_completed:{synced_req_id}",
                                payload={
                                    "event": "REFUND_REQUEST_COMPLETED",
                                    "order_id": str(order.id),
                                    "order_number": order.order_number,
                                    "customer_id": str(order.customer_id),
                                    "refund_amount": f"{target_refund.amount:.2f}",
                                    "stripe_refund_id": refund_result.stripe_refund_id,
                                },
                                next_retry_at=now,
                                status="PENDING",
                                attempts=0,
                                max_attempts=5,
                                created_at=now,
                            )
                        )
                elif order is not None and target_refund.reason not in (
                    _EXPIRY_RACE_REASON,
                    "ORDER_CANCELLED",
                    "PICKING_ADJUSTMENT",
                ):
                    await repo.enqueue_outbox_job_idempotent(
                        OutboxJobModel(
                            id=uuid4(),
                            job_type="SEND_EMAIL",
                            dedupe_key=f"manual_refund:{target_refund.id}",
                            payload={
                                "event": "ORDER_MANUAL_REFUND",
                                "order_id": str(order.id),
                                "order_number": order.order_number,
                                "customer_id": str(order.customer_id),
                                "refund_amount": f"{target_refund.amount:.2f}",
                                "stripe_refund_id": refund_result.stripe_refund_id,
                                "reason": target_refund.reason,
                            },
                            next_retry_at=now,
                            status="PENDING",
                            attempts=0,
                            max_attempts=5,
                            created_at=now,
                        )
                    )

                if order is not None:
                    await repo.add_order_status_history(
                        OrderStatusHistoryModel(
                            id=uuid4(),
                            order_id=order.id,
                            from_status=order.status,
                            to_status=order.status,
                            changed_by_user_id=None,
                            reason=(
                                f"Refunded {refund_amount_eur:.2f} EUR for PaymentIntent "
                                f"{payment_intent_id} ({refund_result.stripe_refund_id})."
                            ),
                            created_at=now,
                        )
                    )
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=None,
                            actor_role=None,
                            action=reason,
                            entity_type="order",
                            entity_id=order.id,
                            before_state={"order_status": order.status},
                            after_state={
                                "order_status": order.status,
                                "payment_status": (
                                    payment.status
                                    if payment is not None
                                    else PaymentStatus.REFUNDED.value
                                ),
                                "stripe_payment_intent_id": payment_intent_id,
                                "stripe_refund_id": refund_result.stripe_refund_id,
                                "refund_amount": f"{refund_amount_eur:.2f}",
                            },
                            created_at=now,
                        )
                    )
                    await self._enqueue_refund_success_email_in_tx(
                        repo,
                        order=order,
                        refund=target_refund,
                        stripe_refund_id=refund_result.stripe_refund_id,
                        now=now,
                    )

            if stripe_event_id is not None:
                event_row = await repo.get_webhook_event_for_update(stripe_event_id)
                if event_row is not None:
                    event_row.status = WebhookEventStatus.PROCESSED.value
                    event_row.processed_at = now

            await uow.commit()
            return transitioned

    async def _mark_refund_failed(
        self,
        *,
        order_id: UUID,
        refund_id: UUID,
        error_message: str,
        stripe_refund_id: str | None = None,
    ) -> bool:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(order_id, for_update=True)
            updated = False
            for entry in refunds:
                if entry.id == refund_id and entry.status == RefundStatus.PENDING.value:
                    if stripe_refund_id and entry.stripe_refund_id is None:
                        entry.stripe_refund_id = stripe_refund_id
                    entry.status = RefundStatus.FAILED.value
                    entry.locked_by = None
                    entry.lease_expires_at = None
                    updated = True
                    break
            if updated and order is not None:
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=None,
                        actor_role=None,
                        action="STRIPE_REFUND_FAILED",
                        entity_type="order",
                        entity_id=order.id,
                        before_state={"refund_status": RefundStatus.PENDING.value},
                        after_state={
                            "refund_status": RefundStatus.FAILED.value,
                            "refund_id": str(refund_id),
                            "error": error_message[:200],
                        },
                        created_at=now,
                    )
                )
            await uow.commit()
            return updated
