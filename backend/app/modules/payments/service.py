import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.checkout.gateway import StripeOperationsGateway, StripePaymentIntentSnapshot
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import (
    OrderModel,
    OrderStatusHistoryModel,
    StockReservationStatus,
)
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
    confirm_pending_order_payment,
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


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _cents_to_eur(cents: Any) -> Decimal | None:
    if isinstance(cents, int) and not isinstance(cents, bool) and cents >= 0:
        return quantize_eur(Decimal(cents) / Decimal(100))
    return None


def _parse_uuid(value: Any) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _extract_event_details(
    event_type: str,
    event_obj: dict[str, Any],
) -> tuple[str | None, UUID | None, Decimal | None, Decimal | None]:
    metadata = event_obj.get("metadata")
    meta_order_id = _parse_uuid(metadata.get("order_id")) if isinstance(metadata, dict) else None

    if event_type.startswith("payment_intent."):
        raw_pi = event_obj.get("id")
        pi_id = raw_pi if isinstance(raw_pi, str) and raw_pi else None
        amount_received = _cents_to_eur(event_obj.get("amount_received"))
        return pi_id, meta_order_id, amount_received, None

    if event_type == "charge.refunded":
        raw_pi = event_obj.get("payment_intent")
        pi_id = raw_pi if isinstance(raw_pi, str) and raw_pi else None
        amount_captured = _cents_to_eur(event_obj.get("amount_captured"))
        amount_refunded = _cents_to_eur(event_obj.get("amount_refunded"))
        return pi_id, meta_order_id, amount_captured, amount_refunded

    return None, meta_order_id, None, None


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
        pi_id, meta_order_id, amount_eur, refunded_eur = _extract_event_details(
            event_type, event_obj
        )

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
                    order_id=meta_order_id,
                )

            resolved_order_id = meta_order_id
            if resolved_order_id is None and pi_id is not None:
                linked_payment = await repo.get_payment_by_stripe_intent_id(pi_id)
                if linked_payment is not None:
                    resolved_order_id = linked_payment.order_id

            if resolved_order_id is None:
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="ignored_unmapped_order",
                )

            if event_type == "payment_intent.succeeded":
                if pi_id is None:
                    raise ValidationDomainError(
                        "payment_intent.succeeded event is missing PaymentIntent id.",
                        code="INVALID_WEBHOOK_PAYLOAD",
                    )
                confirm_outcome = await confirm_pending_order_payment(
                    repo,
                    order_id=resolved_order_id,
                    payment_intent_id=pi_id,
                    now=now,
                    history_reason=f"Confirmed via Stripe webhook {stripe_event_id}.",
                    amount_captured_eur=amount_eur,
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
                if confirm_outcome == "NOT_FOUND":
                    event_row.status = WebhookEventStatus.PROCESSED.value
                    event_row.processed_at = now
                    await uow.commit()
                    return StripeWebhookAckResponse(
                        event_id=stripe_event_id,
                        event_type=event_type,
                        outcome="ignored_missing_order",
                        order_id=resolved_order_id,
                    )

                # confirm_outcome == "CANCELLED_RACE": prepare PENDING refund before leaving lock
                prep = await self._prepare_expiry_race_auto_refund_in_tx(
                    repo,
                    order_id=resolved_order_id,
                    payment_intent_id=pi_id,
                    captured_eur=amount_eur,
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
                order = await repo.get_order_by_id(resolved_order_id, for_update=True)
                if order is not None and pi_id is not None:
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
                order = await repo.get_order_by_id(resolved_order_id, for_update=True)
                payment = await repo.get_payment_by_order_id(resolved_order_id, for_update=True)
                if order is not None and payment is not None:
                    captured_floor = max(
                        payment.amount_captured,
                        amount_eur if amount_eur is not None else ZERO_EUR,
                    )
                    payment.amount_captured = captured_floor
                    target_refunded = refunded_eur if refunded_eur is not None else captured_floor
                    new_refunded = min(
                        captured_floor, max(payment.amount_refunded, target_refunded)
                    )
                    payment.amount_refunded = quantize_eur(new_refunded)
                    if captured_floor > ZERO_EUR and payment.amount_refunded >= captured_floor:
                        payment.status = PaymentStatus.REFUNDED.value
                    elif payment.amount_refunded > ZERO_EUR:
                        payment.status = PaymentStatus.PARTIALLY_REFUNDED.value
                    payment.updated_at = now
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

            else:
                event_row.status = WebhookEventStatus.PROCESSED.value
                event_row.processed_at = now
                await uow.commit()
                return StripeWebhookAckResponse(
                    event_id=stripe_event_id,
                    event_type=event_type,
                    outcome="ignored_event_type",
                    order_id=resolved_order_id,
                )

        # Phase 2 & 3 for EXPIRY_RACE_AUTO_REFUND outside DB locks
        assert pending_refund_info is not None
        refund_order_id, refund_pi_id, refund_amount_eur = pending_refund_info
        await self._finish_expiry_race_auto_refund(
            order_id=refund_order_id,
            payment_intent_id=refund_pi_id,
            refund_amount_eur=refund_amount_eur,
            stripe_event_id=stripe_event_id,
        )
        return StripeWebhookAckResponse(
            event_id=stripe_event_id,
            event_type=event_type,
            outcome="expiry_race_auto_refunded",
            order_id=refund_order_id,
        )

    async def recover_stale_payments(
        self,
        *,
        stale_after: timedelta = timedelta(minutes=2),
        limit: int = 50,
    ) -> StalePaymentRecoverySummary:
        """Scan PENDING_PAYMENT orders, reconcile with Stripe, and clean expired idempotency."""
        now = self._now_fn()
        stale_created_before = now - stale_after
        summary = StalePaymentRecoverySummary()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            candidates = await repo.list_stale_pending_order_candidates(
                stale_created_before=stale_created_before,
                now=now,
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
        return StripePaymentIntentSnapshot(
            payment_intent_id=init_res.payment_intent_id,
            status=status_map.get(init_res.payment_status, "requires_payment_method"),
            amount_cents=to_stripe_cents(total_amount),
            currency="EUR",
            client_secret=init_res.client_secret,
            order_id_metadata=str(order_id),
        )

    async def _confirm_or_refund_recovered_success(
        self,
        *,
        order_id: UUID,
        snapshot: StripePaymentIntentSnapshot,
    ) -> str:
        now = self._now_fn()
        captured_eur = _cents_to_eur(snapshot.amount_cents) if snapshot.amount_cents > 0 else None
        pending_refund: tuple[UUID, str, Decimal] | None = None

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            outcome = await confirm_pending_order_payment(
                repo,
                order_id=order_id,
                payment_intent_id=snapshot.payment_intent_id,
                now=now,
                history_reason="Confirmed succeeded PaymentIntent via RECOVER_STALE_PAYMENTS.",
                amount_captured_eur=captured_eur,
                client_secret=snapshot.client_secret,
            )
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
        await self._finish_expiry_race_auto_refund(
            order_id=r_order_id,
            payment_intent_id=r_pi_id,
            refund_amount_eur=r_amount,
            stripe_event_id=None,
        )
        return "AUTO_REFUNDED"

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
    ) -> None:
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
        elif payment.status not in _TERMINAL_OR_SETTLED_PAYMENT_STATUSES:
            payment.stripe_payment_intent_id = payment_intent_id
            payment.status = target_status
            payment.updated_at = now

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
            payment.stripe_payment_intent_id = payment_intent_id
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

    async def _finish_expiry_race_auto_refund(
        self,
        *,
        order_id: UUID,
        payment_intent_id: str,
        refund_amount_eur: Decimal,
        stripe_event_id: str | None,
    ) -> None:
        refund_result = await self._gateway.create_refund(
            payment_intent_id=payment_intent_id,
            amount_cents=to_stripe_cents(refund_amount_eur),
            reason=_EXPIRY_RACE_REASON,
            idempotency_key=f"refund_expiry_{order_id}",
        )

        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            payment = await repo.get_payment_by_order_id(order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(order_id, for_update=True)

            target_refund: RefundModel | None = None
            for entry in refunds:
                if (
                    entry.reason == _EXPIRY_RACE_REASON
                    and entry.status != RefundStatus.FAILED.value
                ):
                    target_refund = entry
                    break

            if target_refund is not None and target_refund.status != RefundStatus.SUCCEEDED.value:
                target_refund.stripe_refund_id = refund_result.stripe_refund_id
                target_refund.status = RefundStatus.SUCCEEDED.value

            if payment is not None:
                payment.amount_refunded = min(
                    payment.amount_captured,
                    max(payment.amount_refunded, refund_amount_eur),
                )
                if (
                    payment.amount_captured > ZERO_EUR
                    and payment.amount_refunded >= payment.amount_captured
                ):
                    payment.status = PaymentStatus.REFUNDED.value
                else:
                    payment.status = PaymentStatus.PARTIALLY_REFUNDED.value
                payment.updated_at = now

            if order is not None:
                await repo.add_order_status_history(
                    OrderStatusHistoryModel(
                        id=uuid4(),
                        order_id=order.id,
                        from_status=order.status,
                        to_status=order.status,
                        changed_by_user_id=None,
                        reason=(
                            f"Auto-refunded late succeeded PaymentIntent {payment_intent_id} "
                            f"({refund_result.stripe_refund_id}) after order cancellation."
                        ),
                        created_at=now,
                    )
                )
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=None,
                        actor_role=None,
                        action=_EXPIRY_RACE_REASON,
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
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"expiry_auto_refund:{order.id}",
                        payload={
                            "event": _EXPIRY_RACE_REASON,
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "refund_amount": f"{refund_amount_eur:.2f}",
                            "stripe_refund_id": refund_result.stripe_refund_id,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )

            if stripe_event_id is not None:
                event_row = await repo.get_webhook_event_for_update(stripe_event_id)
                if event_row is not None:
                    event_row.status = WebhookEventStatus.PROCESSED.value
                    event_row.processed_at = now

            await uow.commit()
