import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    ExternalServiceUnavailableError,
    PaymentRejectedError,
)
from app.core.money import to_stripe_cents
from app.modules.checkout.gateway import (
    PaymentInitiationResult,
    StripeHttpPaymentGateway,
    StripePaymentIntentSnapshot,
    StripeRefundResult,
)
from app.modules.checkout.models import CHECKOUT_CONFIRM_ENDPOINT, IdempotencyStatus
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.inventory.models import InventoryMovementReason
from app.modules.orders.models import OrderStatus, StockReservationStatus
from app.modules.payments.models import (
    PaymentStatus,
    RefundStatus,
    WebhookEventStatus,
)
from app.modules.payments.service import PaymentLifecycleService
from app.modules.payments.webhook_signature import verify_stripe_signature
from app.modules.slots.models import FulfilmentType

from tests.unit.test_checkout_service import (
    _MemoryCheckoutRepo,
    _MemoryState,
    _seed_checkout_world,
    _SnapshotUoW,
)

WEBHOOK_SECRET = "whsec_unit_test_secret_1234567890"


def _sign_payload(raw_body: bytes, *, secret: str = WEBHOOK_SECRET, timestamp: int) -> str:
    signed = f"{timestamp}.".encode() + raw_body
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={sig}"


class _MockStripeGateway:
    def __init__(self) -> None:
        self.intents: dict[str, StripePaymentIntentSnapshot] = {}
        self.initiate_mode: str = "requires_payment_method"
        self.retrieve_uncertain = False
        self.cancel_uncertain = False
        self.cancel_race_succeeded = False
        self.refund_uncertain = False
        self.create_calls = 0
        self.retrieve_calls = 0
        self.cancel_calls = 0
        self.refund_calls = 0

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
        _ = (order_number, amount_eur, currency, idempotency_key)
        self.create_calls += 1
        pi_id = f"pi_mock_{order_id}"
        if self.initiate_mode == "uncertain":
            raise ExternalServiceUnavailableError("Stripe timeout", code="PAYMENT_STATUS_UNCERTAIN")
        if self.initiate_mode == "rejected":
            raise PaymentRejectedError("Card declined", details=[{"order_id": str(order_id)}])
        self.intents[pi_id] = StripePaymentIntentSnapshot(
            payment_intent_id=pi_id,
            status=self.initiate_mode,
            amount_cents=amount_cents,
            currency="EUR",
            client_secret=f"{pi_id}_secret",
            order_id_metadata=str(order_id),
        )
        pmt_status = (
            PaymentStatus.SUCCEEDED
            if self.initiate_mode == "succeeded"
            else PaymentStatus.AUTHORIZED
            if self.initiate_mode == "processing"
            else PaymentStatus.REQUIRES_PAYMENT
        )
        return PaymentInitiationResult(
            payment_intent_id=pi_id,
            client_secret=f"{pi_id}_secret",
            payment_status=pmt_status,
        )

    async def retrieve_payment_intent(
        self, *, payment_intent_id: str
    ) -> StripePaymentIntentSnapshot | None:
        self.retrieve_calls += 1
        if self.retrieve_uncertain:
            raise ExternalServiceUnavailableError("Stripe timeout", code="PAYMENT_STATUS_UNCERTAIN")
        return self.intents.get(payment_intent_id)

    async def cancel_payment_intent(
        self, *, payment_intent_id: str, idempotency_key: str
    ) -> StripePaymentIntentSnapshot:
        _ = idempotency_key
        self.cancel_calls += 1
        if self.cancel_uncertain:
            raise ExternalServiceUnavailableError("Stripe timeout", code="PAYMENT_STATUS_UNCERTAIN")
        existing = self.intents[payment_intent_id]
        if self.cancel_race_succeeded:
            updated = StripePaymentIntentSnapshot(
                payment_intent_id=payment_intent_id,
                status="succeeded",
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                client_secret=existing.client_secret,
                order_id_metadata=existing.order_id_metadata,
            )
            self.intents[payment_intent_id] = updated
            return updated
        canceled = StripePaymentIntentSnapshot(
            payment_intent_id=payment_intent_id,
            status="canceled",
            amount_cents=existing.amount_cents,
            currency=existing.currency,
            client_secret=existing.client_secret,
            order_id_metadata=existing.order_id_metadata,
        )
        self.intents[payment_intent_id] = canceled
        return canceled

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        _ = (payment_intent_id, reason)
        self.refund_calls += 1
        if self.refund_uncertain:
            raise ExternalServiceUnavailableError(
                "Stripe refund timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return StripeRefundResult(
            stripe_refund_id=f"re_{idempotency_key}",
            status="succeeded",
            amount_cents=amount_cents,
        )


@pytest.mark.unit
def test_verify_stripe_signature_validates_hmac_and_replay_window() -> None:
    body = b'{"id":"evt_1","type":"payment_intent.succeeded"}'
    now_ts = 1_765_000_000
    valid_sig = _sign_payload(body, timestamp=now_ts)
    verify_stripe_signature(
        raw_body=body,
        signature_header=valid_sig,
        webhook_secret=WEBHOOK_SECRET,
        now_epoch=now_ts + 30,
    )

    with pytest.raises(AuthenticationError):
        verify_stripe_signature(
            raw_body=body,
            signature_header=valid_sig,
            webhook_secret="wrong_secret",
            now_epoch=now_ts,
        )

    with pytest.raises(AuthenticationError):
        verify_stripe_signature(
            raw_body=body + b" ",
            signature_header=valid_sig,
            webhook_secret=WEBHOOK_SECRET,
            now_epoch=now_ts,
        )

    with pytest.raises(AuthenticationError):
        verify_stripe_signature(
            raw_body=body,
            signature_header=valid_sig,
            webhook_secret=WEBHOOK_SECRET,
            tolerance_seconds=60,
            now_epoch=now_ts + 120,
        )


@pytest.mark.unit
async def test_stripe_http_gateway_distinguishes_rejection_uncertainty_and_cancel_race() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []
    pi_id = "pi_http_123"
    order_id = uuid4()

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, dict(request.headers)))
        if request.url.path == "/v1/payment_intents":
            idem = request.headers.get("idempotency-key", "")
            if idem == "pi_create_reject":
                return httpx.Response(
                    402, json={"error": {"code": "card_declined", "message": "Card declined."}}
                )
            if idem == "pi_create_503":
                return httpx.Response(503, json={"error": {"message": "Upstream unavailable"}})
            return httpx.Response(
                200,
                json={
                    "id": pi_id,
                    "status": "requires_payment_method",
                    "amount": 1590,
                    "currency": "eur",
                    "client_secret": f"{pi_id}_secret",
                    "metadata": {"order_id": str(order_id)},
                },
            )
        if request.url.path == f"/v1/payment_intents/{pi_id}/cancel":
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "payment_intent_unexpected_state",
                        "message": "Already succeeded",
                    }
                },
            )
        if request.url.path == f"/v1/payment_intents/{pi_id}":
            return httpx.Response(
                200,
                json={
                    "id": pi_id,
                    "status": "succeeded",
                    "amount": 1590,
                    "currency": "eur",
                    "client_secret": f"{pi_id}_secret",
                    "metadata": {"order_id": str(order_id)},
                },
            )
        return httpx.Response(200, json={"id": "re_http_1", "status": "succeeded", "amount": 1590})

    gw = StripeHttpPaymentGateway(
        secret_key="sk_test_123",
        transport=httpx.MockTransport(_handler),
    )

    ok = await gw.initiate_payment(
        order_id=order_id,
        order_number="ORD-1",
        amount_eur=Decimal("15.90"),
        amount_cents=1590,
        currency="EUR",
        idempotency_key=f"pi_create_{order_id}",
    )
    assert ok.payment_intent_id == pi_id
    assert ok.payment_status == PaymentStatus.REQUIRES_PAYMENT

    with pytest.raises(PaymentRejectedError):
        await gw.initiate_payment(
            order_id=order_id,
            order_number="ORD-1",
            amount_eur=Decimal("15.90"),
            amount_cents=1590,
            currency="EUR",
            idempotency_key="pi_create_reject",
        )

    with pytest.raises(ExternalServiceUnavailableError) as err503:
        await gw.initiate_payment(
            order_id=order_id,
            order_number="ORD-1",
            amount_eur=Decimal("15.90"),
            amount_cents=1590,
            currency="EUR",
            idempotency_key="pi_create_503",
        )
    assert err503.value.code == "PAYMENT_STATUS_UNCERTAIN"

    # Cancel hitting payment_intent_unexpected_state re-queries and returns succeeded snapshot
    cancel_res = await gw.cancel_payment_intent(
        payment_intent_id=pi_id,
        idempotency_key="pi_cancel_race",
    )
    assert cancel_res.status == "succeeded"

    refund = await gw.create_refund(
        payment_intent_id=pi_id,
        amount_cents=1590,
        reason="EXPIRY_RACE_AUTO_REFUND",
        idempotency_key="refund_1",
    )
    assert refund.stripe_refund_id == "re_http_1"


@pytest.mark.unit
async def test_webhook_confirmation_dedupe_and_out_of_order_failure_safety() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, addr_id, deliv_slot_id, _coll, id_a, id_b = _seed_checkout_world(state)
    gateway = _MockStripeGateway()
    checkout_svc = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )
    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _SnapshotUoW(state),
        gateway=gateway,
        webhook_secret=WEBHOOK_SECRET,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(
            fulfilment_type=FulfilmentType.DELIVERY,
            slot_id=deliv_slot_id,
            address_id=addr_id,
        ),
        idempotency_key="wh-confirm-key",
    )

    evt_payload: dict[str, Any] = {
        "id": "evt_succ_1",
        "type": "payment_intent.succeeded",
        "data": {
            "object": {
                "id": confirm.payment_intent_id,
                "amount_received": to_stripe_cents(confirm.total_amount),
                "metadata": {"order_id": str(confirm.order_id)},
            }
        },
    }
    raw = json.dumps(evt_payload).encode("utf-8")
    sig = _sign_payload(raw, timestamp=int(now.timestamp()))

    ack1 = await payment_svc.process_stripe_webhook(raw_body=raw, signature_header=sig)
    assert ack1.outcome == "order_confirmed"
    assert state.orders[confirm.order_id].status == OrderStatus.CONFIRMED.value
    assert state.payments[confirm.order_id].status == PaymentStatus.SUCCEEDED.value
    assert state.inventory[id_a].on_hand_qty == Decimal("9.000")
    assert state.inventory[id_a].reserved_qty == Decimal("0.000")
    assert state.inventory[id_b].on_hand_qty == Decimal("9.000")
    assert state.inventory[id_b].reserved_qty == Decimal("0.000")
    assert all(r.status == StockReservationStatus.COMMITTED.value for r in state.stock_reservations)
    assert len(state.inventory_movements) == 2
    assert all(
        m.reason == InventoryMovementReason.ORDER_COMMIT.value for m in state.inventory_movements
    )
    assert len(state.outbox_jobs) == 1
    assert state.webhook_events["evt_succ_1"].status == WebhookEventStatus.PROCESSED.value
    assert state.webhook_events["evt_succ_1"].processed_at is not None

    # Duplicate event delivery returns 200 duplicate_ignored without duplicating commits/outbox
    ack2 = await payment_svc.process_stripe_webhook(raw_body=raw, signature_header=sig)
    assert ack2.outcome == "duplicate_ignored"
    assert len(state.inventory_movements) == 2
    assert len(state.outbox_jobs) == 1

    # Different payload sharing same event_id raises 409 conflict
    tampered_raw = json.dumps({**evt_payload, "type": "payment_intent.canceled"}).encode("utf-8")
    with pytest.raises(ConflictError):
        await payment_svc.process_stripe_webhook(
            raw_body=tampered_raw,
            signature_header=_sign_payload(tampered_raw, timestamp=int(now.timestamp())),
        )

    # Out-of-order payment_failed after order is already CONFIRMED never downgrades order/stock
    late_fail = json.dumps(
        {
            "id": "evt_late_fail",
            "type": "payment_intent.payment_failed",
            "data": {
                "object": {
                    "id": confirm.payment_intent_id,
                    "metadata": {"order_id": str(confirm.order_id)},
                }
            },
        }
    ).encode("utf-8")
    fail_ack = await payment_svc.process_stripe_webhook(
        raw_body=late_fail,
        signature_header=_sign_payload(late_fail, timestamp=int(now.timestamp())),
    )
    assert fail_ack.outcome == "no_op_non_pending"
    assert state.orders[confirm.order_id].status == OrderStatus.CONFIRMED.value
    assert state.slots[deliv_slot_id].reserved_count == 1


@pytest.mark.unit
async def test_recover_stale_payments_preserves_uncertain_and_triggers_expiry_auto_refund() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, id_a, _id_b = _seed_checkout_world(state)
    gateway = _MockStripeGateway()
    checkout_svc = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )
    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _SnapshotUoW(state),
        gateway=gateway,
        webhook_secret=WEBHOOK_SECRET,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="stale-exp-1",
    )

    # 1. Before 15m expiry, even if > 2m old, holds stay intact
    state.now = now + timedelta(minutes=5)
    summary_unexpired = await payment_svc.recover_stale_payments()
    assert summary_unexpired.preserved_unexpired == 1
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value

    # 2. Past 15m expiry, if Stripe cancel times out (uncertain), NEVER release holds!
    state.now = now + timedelta(minutes=20)
    gateway.cancel_uncertain = True
    summary_uncertain = await payment_svc.recover_stale_payments()
    assert summary_uncertain.preserved_uncertain == 1
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value
    assert state.inventory[id_a].reserved_qty == Decimal("1.000")
    assert state.promos["SAVE2"].current_uses == 1

    # 3. Cancel succeeds on next sweep -> expires reservations, releases slot & promo
    gateway.cancel_uncertain = False
    summary_expired = await payment_svc.recover_stale_payments()
    assert summary_expired.expired_released == 1
    assert state.orders[confirm.order_id].status == OrderStatus.CANCELLED.value
    assert state.slots[coll_slot_id].reserved_count == 0
    assert state.inventory[id_a].reserved_qty == Decimal("0.000")
    assert state.promos["SAVE2"].current_uses == 0
    assert len(state.redemptions) == 0

    # 4. Late payment_intent.succeeded webhook after expiry triggers exactly one auto-refund
    late_succ = json.dumps(
        {
            "id": "evt_late_succ_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": confirm.payment_intent_id,
                    "amount_received": to_stripe_cents(confirm.total_amount),
                    "metadata": {"order_id": str(confirm.order_id)},
                }
            },
        }
    ).encode("utf-8")
    ack_refund = await payment_svc.process_stripe_webhook(
        raw_body=late_succ,
        signature_header=_sign_payload(late_succ, timestamp=int(state.now.timestamp())),
    )
    assert ack_refund.outcome == "expiry_race_auto_refunded"
    assert state.orders[confirm.order_id].status == OrderStatus.CANCELLED.value
    assert len(state.refunds) == 1
    assert state.refunds[0].reason == "EXPIRY_RACE_AUTO_REFUND"
    assert state.refunds[0].status == RefundStatus.SUCCEEDED.value
    assert state.payments[confirm.order_id].status == PaymentStatus.REFUNDED.value
    assert gateway.refund_calls == 1

    # Distinct duplicate succeeded event (different event_id) also never creates second refund
    late_succ2 = json.dumps(
        {
            "id": "evt_late_succ_2",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": confirm.payment_intent_id,
                    "amount_received": to_stripe_cents(confirm.total_amount),
                    "metadata": {"order_id": str(confirm.order_id)},
                }
            },
        }
    ).encode("utf-8")
    ack_refund2 = await payment_svc.process_stripe_webhook(
        raw_body=late_succ2,
        signature_header=_sign_payload(late_succ2, timestamp=int(state.now.timestamp())),
    )
    assert ack_refund2.outcome == "already_auto_refunded"
    assert len(state.refunds) == 1
    assert gateway.refund_calls == 1


@pytest.mark.unit
async def test_recover_stale_payments_recovers_crash_after_phase_b_when_succeeded() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, _id_a, _id_b = _seed_checkout_world(state)
    gateway = _MockStripeGateway()
    checkout_svc = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )
    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _SnapshotUoW(state),
        gateway=gateway,
        webhook_secret=WEBHOOK_SECRET,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    # Simulate Phase B uncertainty (Tx1 + IN_PROGRESS committed, no PaymentModel row yet)
    gateway.initiate_mode = "uncertain"
    req = CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id)
    with pytest.raises(ExternalServiceUnavailableError):
        await checkout_svc.confirm_checkout(user_id, req, idempotency_key="crash-key-1")

    order = next(iter(state.orders.values()))
    assert len(state.payments) == 0

    # Meanwhile Stripe actually created & succeeded pi_mock_{order_id} under pi_create_{order_id}
    gateway.initiate_mode = "succeeded"
    state.now = now + timedelta(minutes=3)
    summary = await payment_svc.recover_stale_payments()
    assert summary.confirmed == 1
    assert order.status == OrderStatus.CONFIRMED.value
    assert state.payments[order.id].status == PaymentStatus.SUCCEEDED.value

    # Retry checkout with original Idempotency-Key returns COMPLETED 201 without calling Stripe
    calls_before = gateway.create_calls
    idem_entry = state.idempotency[(user_id, CHECKOUT_CONFIRM_ENDPOINT, "crash-key-1")]
    assert idem_entry.status == IdempotencyStatus.COMPLETED.value
    replayed = await checkout_svc.confirm_checkout(user_id, req, idempotency_key="crash-key-1")
    assert replayed.order_id == order.id
    assert replayed.status == OrderStatus.CONFIRMED
    assert gateway.create_calls == calls_before
