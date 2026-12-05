import asyncio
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
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import to_stripe_cents
from app.modules.checkout.gateway import (
    LocalSimulatedPaymentGateway,
    PaymentInitiationResult,
    StripeHttpPaymentGateway,
    StripePaymentIntentSnapshot,
    StripeRefundResult,
    StripeRefundSnapshot,
)
from app.modules.checkout.models import CHECKOUT_CONFIRM_ENDPOINT, IdempotencyStatus
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.inventory.models import InventoryMovementReason
from app.modules.orders.models import OrderStatus, StockReservationModel, StockReservationStatus
from app.modules.payments.models import (
    PaymentStatus,
    RefundModel,
    RefundStatus,
    WebhookEventStatus,
)
from app.modules.payments.service import PaymentLifecycleService
from app.modules.payments.transitions import (
    confirm_pending_order_payment,
    release_pending_order_holds,
)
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
        self.refunds: dict[str, StripeRefundSnapshot] = {}
        self.refunds_by_idempotency_key: dict[str, StripeRefundSnapshot] = {}
        self.initiate_mode: str = "requires_payment_method"
        self.retrieve_uncertain = False
        self.cancel_uncertain = False
        self.cancel_race_succeeded = False
        self.refund_uncertain = False
        self.retrieve_refund_uncertain = False
        self.next_refund_status: str = "succeeded"
        self.next_refund_amount_delta_cents: int = 0
        self.create_calls = 0
        self.retrieve_calls = 0
        self.cancel_calls = 0
        self.refund_calls = 0
        self.retrieve_refund_calls = 0
        self.find_refund_by_idempotency_calls = 0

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
        _ = reason
        self.refund_calls += 1
        if self.refund_uncertain:
            raise ExternalServiceUnavailableError(
                "Stripe refund timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        refund_id = f"re_{idempotency_key}"
        returned_cents = amount_cents + self.next_refund_amount_delta_cents
        snapshot = StripeRefundSnapshot(
            stripe_refund_id=refund_id,
            payment_intent_id=payment_intent_id,
            status=self.next_refund_status,
            amount_cents=returned_cents,
            currency="EUR",
            idempotency_key_metadata=idempotency_key,
        )
        self.refunds[refund_id] = snapshot
        self.refunds_by_idempotency_key[idempotency_key] = snapshot
        return StripeRefundResult(
            stripe_refund_id=refund_id,
            status=self.next_refund_status,
            amount_cents=returned_cents,
        )

    async def retrieve_refund(
        self,
        *,
        refund_id: str,
    ) -> StripeRefundSnapshot | None:
        self.retrieve_refund_calls += 1
        if self.retrieve_refund_uncertain:
            raise ExternalServiceUnavailableError(
                "Stripe retrieve refund timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return self.refunds.get(refund_id)

    async def find_refund_by_idempotency_key(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripeRefundSnapshot | None:
        self.find_refund_by_idempotency_calls += 1
        if self.retrieve_refund_uncertain:
            raise ExternalServiceUnavailableError(
                "Stripe list refunds timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        snap = self.refunds_by_idempotency_key.get(idempotency_key)
        if snap is not None and snap.payment_intent_id in (None, payment_intent_id):
            return snap
        return None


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
                "amount": to_stripe_cents(confirm.total_amount),
                "amount_received": to_stripe_cents(confirm.total_amount),
                "currency": "eur",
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
                    "amount": to_stripe_cents(confirm.total_amount),
                    "amount_received": to_stripe_cents(confirm.total_amount),
                    "currency": "eur",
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
                    "amount": to_stripe_cents(confirm.total_amount),
                    "amount_received": to_stripe_cents(confirm.total_amount),
                    "currency": "eur",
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


@pytest.mark.unit
async def test_webhook_rejects_pi_mismatch_currency_mismatch_and_amount_mismatch() -> None:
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

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="validate-wh-1",
    )
    expected_cents = to_stripe_cents(confirm.total_amount)

    bad_cases: list[tuple[str, dict[str, Any], type[Exception], str]] = [
        (
            "evt_bad_pi",
            {
                "id": "pi_unrelated_other",
                "amount": expected_cents,
                "amount_received": expected_cents,
                "currency": "eur",
                "metadata": {"order_id": str(confirm.order_id)},
            },
            ConflictError,
            "PAYMENT_INTENT_MISMATCH",
        ),
        (
            "evt_bad_currency",
            {
                "id": confirm.payment_intent_id,
                "amount": expected_cents,
                "amount_received": expected_cents,
                "currency": "usd",
                "metadata": {"order_id": str(confirm.order_id)},
            },
            ValidationDomainError,
            "PAYMENT_CURRENCY_MISMATCH",
        ),
        (
            "evt_bad_amount",
            {
                "id": confirm.payment_intent_id,
                "amount": expected_cents - 100,
                "amount_received": expected_cents - 100,
                "currency": "eur",
                "metadata": {"order_id": str(confirm.order_id)},
            },
            ValidationDomainError,
            "PAYMENT_AMOUNT_MISMATCH",
        ),
    ]
    for eid, obj, exc_cls, expected_code in bad_cases:
        raw = json.dumps(
            {"id": eid, "type": "payment_intent.succeeded", "data": {"object": obj}}
        ).encode("utf-8")
        with pytest.raises(exc_cls) as exc_info:
            await payment_svc.process_stripe_webhook(
                raw_body=raw,
                signature_header=_sign_payload(raw, timestamp=int(now.timestamp())),
            )
        assert getattr(exc_info.value, "code", None) == expected_code
        assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value
        assert eid not in state.webhook_events


@pytest.mark.unit
async def test_already_confirmed_preserves_partial_refund_and_guards_pi_binding() -> None:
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

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="already-conf-1",
    )
    repo = _MemoryCheckoutRepo(state)

    # Confirm normally first
    res1 = await confirm_pending_order_payment(
        repo,
        order_id=confirm.order_id,
        payment_intent_id=confirm.payment_intent_id,
        now=now,
        history_reason="Initial confirmation",
        amount_captured_eur=confirm.total_amount,
    )
    assert res1 == "CONFIRMED"

    # Partially refund the payment -> duplicate ALREADY_CONFIRMED must preserve PARTIALLY_REFUNDED
    pmt = state.payments[confirm.order_id]
    pmt.status = PaymentStatus.PARTIALLY_REFUNDED.value
    pmt.amount_refunded = Decimal("2.00")

    res2 = await confirm_pending_order_payment(
        repo,
        order_id=confirm.order_id,
        payment_intent_id=confirm.payment_intent_id,
        now=now,
        history_reason="Late duplicate confirmation",
        amount_captured_eur=confirm.total_amount,
    )
    assert res2 == "ALREADY_CONFIRMED"
    assert pmt.status == PaymentStatus.PARTIALLY_REFUNDED.value
    assert pmt.amount_refunded == Decimal("2.00")

    # Wrong PaymentIntent ID on already-confirmed order must be rejected
    with pytest.raises(ConflictError) as mismatch_exc:
        await confirm_pending_order_payment(
            repo,
            order_id=confirm.order_id,
            payment_intent_id="pi_different",
            now=now,
            history_reason="Mismatched PI",
            amount_captured_eur=confirm.total_amount,
        )
    assert mismatch_exc.value.code == "PAYMENT_INTENT_MISMATCH"


@pytest.mark.unit
async def test_missing_inventory_record_aborts_commit_and_release_cleanly() -> None:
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

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="missing-inv-1",
    )

    # Remove inventory row to simulate missing inventory record
    del state.inventory[id_a]
    async with _SnapshotUoW(state):
        repo = _MemoryCheckoutRepo(state)
        with pytest.raises(ConflictError) as commit_exc:
            await confirm_pending_order_payment(
                repo,
                order_id=confirm.order_id,
                payment_intent_id=confirm.payment_intent_id,
                now=now,
                history_reason="Attempt commit with missing inventory",
            )
        assert commit_exc.value.code == "INVENTORY_RECORD_MISSING"

    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value
    assert len(state.inventory_movements) == 0

    async with _SnapshotUoW(state):
        repo = _MemoryCheckoutRepo(state)
        with pytest.raises(ConflictError) as rel_exc:
            await release_pending_order_holds(
                repo,
                order_id=confirm.order_id,
                now=now,
                target_reservation_status=StockReservationStatus.RELEASED,
                target_payment_status=PaymentStatus.FAILED,
                payment_intent_id=confirm.payment_intent_id,
                history_reason="Attempt release with missing inventory",
                audit_action="TEST_MISSING_INV",
            )
        assert rel_exc.value.code == "INVENTORY_RECORD_MISSING"


@pytest.mark.unit
async def test_pending_refund_reconciled_by_recovery_and_charge_refunded_webhook() -> None:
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

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="pending-ref-1",
    )
    order = state.orders[confirm.order_id]
    order.status = OrderStatus.CANCELLED.value
    pmt = state.payments[confirm.order_id]
    pmt.status = PaymentStatus.SUCCEEDED.value
    pmt.amount_captured = order.total_amount

    # Simulate Phase 1 RefundModel(PENDING) where Stripe succeeded before Phase 3 commit failed
    stuck_refund = RefundModel(
        id=uuid4(),
        payment_id=pmt.id,
        order_id=order.id,
        stripe_refund_id=None,
        amount=order.total_amount,
        reason="EXPIRY_RACE_AUTO_REFUND",
        status=RefundStatus.PENDING.value,
        created_at=now - timedelta(minutes=3),
    )
    state.refunds.append(stuck_refund)

    # Path A: RECOVER_STALE_PAYMENTS reconciles stuck PENDING refund idempotently
    summary = await payment_svc.recover_stale_payments()
    assert summary.reconciled_pending_refunds == 1
    assert stuck_refund.status == RefundStatus.SUCCEEDED.value
    assert stuck_refund.stripe_refund_id == f"re_refund_expiry_{order.id}"
    assert pmt.status == PaymentStatus.REFUNDED.value
    assert len(state.outbox_jobs) == 1

    # Path B: charge.refunded reconciliation strictly verifies identity, status, and exact amount
    stuck_refund2 = RefundModel(
        id=uuid4(),
        payment_id=pmt.id,
        order_id=order.id,
        stripe_refund_id=None,
        amount=order.total_amount,
        reason="EXPIRY_RACE_AUTO_REFUND",
        status=RefundStatus.PENDING.value,
        created_at=now,
    )
    state.refunds.append(stuck_refund2)
    pmt.status = PaymentStatus.SUCCEEDED.value
    pmt.amount_refunded = Decimal("0.00")
    cents = to_stripe_cents(order.total_amount)

    # B1: Manual partial refund (no idempotency_key) leaves local PENDING untouched
    partial_evt = json.dumps(
        {
            "id": "evt_chg_partial_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "payment_intent": pmt.stripe_payment_intent_id,
                    "amount": cents,
                    "amount_captured": cents,
                    "amount_refunded": 300,
                    "currency": "eur",
                    "refunds": {
                        "data": [
                            {
                                "id": "re_manual_partial",
                                "amount": 300,
                                "currency": "eur",
                                "status": "succeeded",
                                "payment_intent": pmt.stripe_payment_intent_id,
                                "metadata": {},
                            }
                        ]
                    },
                    "metadata": {"order_id": str(order.id)},
                }
            },
        }
    ).encode("utf-8")
    partial_ack = await payment_svc.process_stripe_webhook(
        raw_body=partial_evt,
        signature_header=_sign_payload(partial_evt, timestamp=int(now.timestamp())),
    )
    assert partial_ack.outcome == "refund_synced"
    assert pmt.status == PaymentStatus.PARTIALLY_REFUNDED.value
    assert pmt.amount_refunded == Decimal("3.00")
    assert stuck_refund2.status == RefundStatus.PENDING.value

    # B2: Full amount_refunded without matching idempotency_key/stripe_refund_id leaves PENDING
    unattributed_full = json.dumps(
        {
            "id": "evt_chg_unattr_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "payment_intent": pmt.stripe_payment_intent_id,
                    "amount": cents,
                    "amount_captured": cents,
                    "amount_refunded": cents,
                    "currency": "eur",
                    "refunds": {
                        "data": [
                            {
                                "id": "re_manual_other",
                                "amount": cents,
                                "currency": "eur",
                                "status": "succeeded",
                                "payment_intent": pmt.stripe_payment_intent_id,
                                "metadata": {},
                            }
                        ]
                    },
                    "metadata": {"order_id": str(order.id)},
                }
            },
        }
    ).encode("utf-8")
    await payment_svc.process_stripe_webhook(
        raw_body=unattributed_full,
        signature_header=_sign_payload(unattributed_full, timestamp=int(now.timestamp())),
    )
    assert stuck_refund2.status == RefundStatus.PENDING.value
    assert stuck_refund2.stripe_refund_id is None

    # B3: Attributed charge.refunded matching PI + idempotency_key + exact amount reconciles PENDING
    attributed_evt = json.dumps(
        {
            "id": "evt_chg_ref_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "payment_intent": pmt.stripe_payment_intent_id,
                    "amount": cents,
                    "amount_captured": cents,
                    "amount_refunded": cents,
                    "currency": "eur",
                    "refunds": {
                        "data": [
                            {
                                "id": "re_from_charge_wh",
                                "amount": cents,
                                "currency": "eur",
                                "status": "succeeded",
                                "payment_intent": pmt.stripe_payment_intent_id,
                                "metadata": {
                                    "idempotency_key": f"refund_expiry_{order.id}",
                                    "system_reason": "EXPIRY_RACE_AUTO_REFUND",
                                },
                            }
                        ]
                    },
                    "metadata": {"order_id": str(order.id)},
                }
            },
        }
    ).encode("utf-8")
    ack = await payment_svc.process_stripe_webhook(
        raw_body=attributed_evt,
        signature_header=_sign_payload(attributed_evt, timestamp=int(now.timestamp())),
    )
    assert ack.outcome == "refund_synced"
    assert stuck_refund2.status == RefundStatus.SUCCEEDED.value
    assert stuck_refund2.stripe_refund_id == "re_from_charge_wh"
    assert pmt.status == PaymentStatus.REFUNDED.value

    # B4: Stored stripe_refund_id on PENDING refund reconciles on matching status & exact amount
    stored_pending = RefundModel(
        id=uuid4(),
        payment_id=pmt.id,
        order_id=order.id,
        stripe_refund_id="re_stored_1",
        amount=Decimal("2.00"),
        reason="ADMIN_MANUAL_REFUND",
        status=RefundStatus.PENDING.value,
        created_at=now,
    )
    state.refunds.append(stored_pending)
    stored_evt = json.dumps(
        {
            "id": "evt_chg_stored_1",
            "type": "charge.refunded",
            "data": {
                "object": {
                    "payment_intent": pmt.stripe_payment_intent_id,
                    "amount": cents,
                    "amount_captured": cents,
                    "amount_refunded": cents,
                    "currency": "eur",
                    "refunds": {
                        "data": [
                            {
                                "id": "re_stored_1",
                                "amount": 200,
                                "currency": "eur",
                                "status": "succeeded",
                                "payment_intent": pmt.stripe_payment_intent_id,
                            }
                        ]
                    },
                    "metadata": {"order_id": str(order.id)},
                }
            },
        }
    ).encode("utf-8")
    await payment_svc.process_stripe_webhook(
        raw_body=stored_evt,
        signature_header=_sign_payload(stored_evt, timestamp=int(now.timestamp())),
    )
    assert stored_pending.status == RefundStatus.SUCCEEDED.value


@pytest.mark.unit
async def test_recover_stale_payments_refuses_mismatched_snapshot_amount_currency_or_metadata() -> (
    None
):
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

    confirm = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="rec-mismatch-1",
    )
    state.now = now + timedelta(minutes=20)

    # Corrupt Stripe snapshot with mismatched order metadata & wrong amount
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="succeeded",
        amount_cents=100,
        currency="USD",
        client_secret=confirm.client_secret,
        order_id_metadata=str(uuid4()),
        amount_received_cents=100,
    )
    summary = await payment_svc.recover_stale_payments()
    assert summary.preserved_uncertain == 1
    assert summary.confirmed == 0
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value


@pytest.mark.unit
async def test_sync_customer_order_payment_verifies_stripe_state_and_is_idempotent() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, _pa, _pb = _seed_checkout_world(state)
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
        idempotency_key="sync-unit-1",
    )
    expected_cents = to_stripe_cents(confirm.total_amount)

    # 1. IDOR check for another customer
    with pytest.raises(NotFoundError, match="Order not found"):
        await payment_svc.sync_customer_order_payment(user_id=uuid4(), order_id=confirm.order_id)

    # 2. Non-success Stripe states keep PENDING_PAYMENT
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="requires_action",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
    )
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value
    assert state.payments[confirm.order_id].status == PaymentStatus.REQUIRES_PAYMENT.value

    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="processing",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
    )
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value
    assert state.payments[confirm.order_id].status == PaymentStatus.AUTHORIZED.value

    # 3. Underpaid / mismatched succeeded PaymentIntent is rejected without confirming
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="succeeded",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
        amount_received_cents=expected_cents - 100,
    )
    with pytest.raises(ConflictError) as mismatch_exc:
        await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert mismatch_exc.value.code == "PAYMENT_VERIFICATION_MISMATCH"
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value

    # 4. Exact verified Stripe succeeded confirms order & commits holds
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="succeeded",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
        amount_received_cents=expected_cents,
    )
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert state.orders[confirm.order_id].status == OrderStatus.CONFIRMED.value
    assert state.payments[confirm.order_id].status == PaymentStatus.SUCCEEDED.value
    assert state.payments[confirm.order_id].amount_captured == confirm.total_amount
    assert all(
        r.status == StockReservationStatus.COMMITTED.value
        for r in state.stock_reservations
        if r.order_id == confirm.order_id
    )

    # 5. Repeated call after CONFIRMED is a safe idempotent no-op without extra Stripe calls
    calls_before_repeat = gateway.retrieve_calls
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert gateway.retrieve_calls == calls_before_repeat
    assert state.orders[confirm.order_id].status == OrderStatus.CONFIRMED.value


@pytest.mark.unit
async def test_sync_customer_order_payment_canceled_releases_and_uncertain_preserves() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, _pa, _pb = _seed_checkout_world(state)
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
        idempotency_key="sync-cancel-1",
    )
    expected_cents = to_stripe_cents(confirm.total_amount)

    gateway.retrieve_uncertain = True
    with pytest.raises(ExternalServiceUnavailableError) as exc_info:
        await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert exc_info.value.code == "PAYMENT_STATUS_UNCERTAIN"
    assert state.orders[confirm.order_id].status == OrderStatus.PENDING_PAYMENT.value

    gateway.retrieve_uncertain = False
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="canceled",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
    )
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert state.orders[confirm.order_id].status == OrderStatus.CANCELLED.value
    assert state.payments[confirm.order_id].status == PaymentStatus.CANCELLED.value

    # Terminal CANCELLED state never regresses even if gateway later looks different
    gateway.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirm.payment_intent_id,
        status="succeeded",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirm.client_secret,
        order_id_metadata=str(confirm.order_id),
        amount_received_cents=expected_cents,
    )
    await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=confirm.order_id)
    assert state.orders[confirm.order_id].status == OrderStatus.CANCELLED.value


@pytest.mark.unit
async def test_local_simulated_gateway_persists_and_enforces_invariants() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    uow_factory = lambda: _SnapshotUoW(state)  # noqa: E731
    repo_factory = lambda _s: _MemoryCheckoutRepo(state)  # noqa: E731

    gw1 = LocalSimulatedPaymentGateway(
        app_env="local",
        uow_factory=uow_factory,
        repo_factory=repo_factory,
        now_fn=lambda: state.now,
    )
    order_id = uuid4()
    init_res = await gw1.initiate_payment(
        order_id=order_id,
        order_number="ORD-SIM-01",
        amount_eur=Decimal("15.90"),
        amount_cents=1590,
        currency="EUR",
        idempotency_key=f"pi_create_{order_id}",
    )
    assert init_res.payment_intent_id == f"pi_sim_{order_id}"
    assert init_res.payment_status == PaymentStatus.REQUIRES_PAYMENT

    # Re-instantiate gateway (simulates app restart / separate worker process)
    gw2 = LocalSimulatedPaymentGateway(
        app_env="local",
        uow_factory=uow_factory,
        repo_factory=repo_factory,
        now_fn=lambda: state.now,
    )
    retrieved = await gw2.retrieve_payment_intent(payment_intent_id=init_res.payment_intent_id)
    assert retrieved is not None
    assert retrieved.status == "requires_payment_method"
    assert retrieved.amount_cents == 1590
    assert retrieved.order_id_metadata == str(order_id)

    # Absent simulated intent cannot be fabricated into succeeded
    with pytest.raises(NotFoundError) as missing_exc:
        await gw2.simulate_payment_outcome(
            payment_intent_id=f"pi_sim_{uuid4()}",
            order_id=order_id,
            amount_cents=1590,
            outcome="succeeded",
        )
    assert missing_exc.value.code == "SIMULATED_PAYMENT_INTENT_NOT_FOUND"

    # Mismatched order, amount, or currency rejected
    with pytest.raises(ConflictError) as bad_order_exc:
        await gw2.simulate_payment_outcome(
            payment_intent_id=init_res.payment_intent_id,
            order_id=uuid4(),
            amount_cents=1590,
            outcome="succeeded",
        )
    assert bad_order_exc.value.code == "PAYMENT_VERIFICATION_MISMATCH"

    with pytest.raises(ConflictError) as bad_amt_exc:
        await gw2.simulate_payment_outcome(
            payment_intent_id=init_res.payment_intent_id,
            order_id=order_id,
            amount_cents=999,
            outcome="succeeded",
        )
    assert bad_amt_exc.value.code == "PAYMENT_VERIFICATION_MISMATCH"

    with pytest.raises(ValidationDomainError) as bad_curr_exc:
        await gw2.simulate_payment_outcome(
            payment_intent_id=init_res.payment_intent_id,
            order_id=order_id,
            amount_cents=1590,
            currency="USD",
            outcome="succeeded",
        )
    assert bad_curr_exc.value.code == "PAYMENT_CURRENCY_MISMATCH"

    # Valid transition -> idempotent repeat -> conflicting transition rejected
    snap1 = await gw2.simulate_payment_outcome(
        payment_intent_id=init_res.payment_intent_id,
        order_id=order_id,
        amount_cents=1590,
        outcome="succeeded",
    )
    assert snap1.status == "succeeded"
    assert snap1.amount_received_cents == 1590

    snap_dup = await gw2.simulate_payment_outcome(
        payment_intent_id=init_res.payment_intent_id,
        order_id=order_id,
        amount_cents=1590,
        outcome="succeeded",
    )
    assert snap_dup.status == "succeeded"

    with pytest.raises(ConflictError) as conflict_exc:
        await gw2.simulate_payment_outcome(
            payment_intent_id=init_res.payment_intent_id,
            order_id=order_id,
            amount_cents=1590,
            outcome="canceled",
        )
    assert conflict_exc.value.code == "INVALID_PAYMENT_STATE"

    # Separate order canceled -> conflicting succeeded rejected
    order2_id = uuid4()
    init2 = await gw1.initiate_payment(
        order_id=order2_id,
        order_number="ORD-SIM-02",
        amount_eur=Decimal("10.00"),
        amount_cents=1000,
        currency="EUR",
        idempotency_key=f"pi_create_{order2_id}",
    )
    canceled = await gw2.simulate_payment_outcome(
        payment_intent_id=init2.payment_intent_id,
        order_id=order2_id,
        amount_cents=1000,
        outcome="canceled",
    )
    assert canceled.status == "canceled"
    assert (
        await gw2.simulate_payment_outcome(
            payment_intent_id=init2.payment_intent_id,
            order_id=order2_id,
            amount_cents=1000,
            outcome="canceled",
        )
    ).status == "canceled"
    with pytest.raises(ConflictError) as rev_conflict:
        await gw2.simulate_payment_outcome(
            payment_intent_id=init2.payment_intent_id,
            order_id=order2_id,
            amount_cents=1000,
            outcome="succeeded",
        )
    assert rev_conflict.value.code == "INVALID_PAYMENT_STATE"


@pytest.mark.unit
async def test_sync_customer_order_payment_revalidates_locks_on_races_and_inactive_holds() -> None:
    class _BarrierGateway(_MockStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.pause_next = False

        async def retrieve_payment_intent(
            self, *, payment_intent_id: str
        ) -> StripePaymentIntentSnapshot | None:
            if self.pause_next:
                self.pause_next = False
                self.entered.set()
                await self.release.wait()
            return await super().retrieve_payment_intent(payment_intent_id=payment_intent_id)

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, id_a, _pb = _seed_checkout_world(state)
    gateway = _BarrierGateway()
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

    # 1. Cancel order while sync is fetching a 'processing' snapshot -> no payment regression
    c1 = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="race-unit-1",
    )
    c1_cents = to_stripe_cents(c1.total_amount)
    gateway.intents[c1.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=c1.payment_intent_id,
        status="processing",
        amount_cents=c1_cents,
        currency="EUR",
        client_secret=c1.client_secret,
        order_id_metadata=str(c1.order_id),
    )
    gateway.pause_next = True
    sync_task = asyncio.create_task(
        payment_svc.sync_customer_order_payment(user_id=user_id, order_id=c1.order_id)
    )
    await gateway.entered.wait()

    # Concurrently cancel via webhook while sync is outside DB locks
    cancel_raw = json.dumps(
        {
            "id": "evt_race_cancel_1",
            "type": "payment_intent.canceled",
            "data": {
                "object": {
                    "id": c1.payment_intent_id,
                    "amount": c1_cents,
                    "currency": "eur",
                    "metadata": {"order_id": str(c1.order_id)},
                }
            },
        }
    ).encode("utf-8")
    await payment_svc.process_stripe_webhook(
        raw_body=cancel_raw,
        signature_header=_sign_payload(cancel_raw, timestamp=int(state.now.timestamp())),
    )
    gateway.release.set()
    await sync_task

    assert state.orders[c1.order_id].status == OrderStatus.CANCELLED.value
    assert state.payments[c1.order_id].status == PaymentStatus.CANCELLED.value
    assert state.inventory[id_a].reserved_qty == Decimal("0.000")

    # 2. If reservations are inactive while order still PENDING_PAYMENT -> reject before confirm
    c2_order_id = uuid4()
    # Re-seed cart item for order 2
    from app.modules.cart.models import CartItemModel
    from app.modules.customers.models import SubstitutionPreference

    _ = c2_order_id
    cart = next(iter(state.carts.values()))
    state.cart_items[(cart.id, id_a)] = CartItemModel(
        id=uuid4(),
        cart_id=cart.id,
        product_id=id_a,
        quantity=Decimal("5.000"),
        substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        unit_price_snapshot_eur=state.products[id_a].unit_price_incl_vat,
        deposit_snapshot_eur=state.products[id_a].deposit_amount_eur,
        tax_rate_snapshot=Decimal("0.0000"),
    )
    c2 = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="race-unit-2",
    )
    c2_cents = to_stripe_cents(c2.total_amount)
    gateway.intents[c2.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=c2.payment_intent_id,
        status="succeeded",
        amount_cents=c2_cents,
        currency="EUR",
        client_secret=c2.client_secret,
        order_id_metadata=str(c2.order_id),
        amount_received_cents=c2_cents,
    )
    for res in state.stock_reservations:
        if res.order_id == c2.order_id:
            res.status = StockReservationStatus.EXPIRED.value
    with pytest.raises(ConflictError) as res_exc:
        await payment_svc.sync_customer_order_payment(user_id=user_id, order_id=c2.order_id)
    assert res_exc.value.code == "RESERVATION_NOT_ACTIVE"
    assert state.orders[c2.order_id].status == OrderStatus.PENDING_PAYMENT.value


@pytest.mark.unit
async def test_get_customer_order_payment_session_guards_ownership_status_and_usability() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, _pa, _pb = _seed_checkout_world(state)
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

    confirmed = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="pay-session-1",
    )

    # 1. Retryable states (requires_payment_method, requires_action) return active client_secret
    session = await payment_svc.get_customer_order_payment_session(
        user_id=user_id,
        order_id=confirmed.order_id,
    )
    assert session.order_id == confirmed.order_id
    assert session.payment_intent_id == confirmed.payment_intent_id
    assert session.client_secret == confirmed.client_secret
    assert session.stripe_status == "requires_payment_method"
    assert session.currency == "EUR"
    assert session.amount_eur == confirmed.total_amount

    expected_cents = to_stripe_cents(confirmed.total_amount)
    gateway.intents[confirmed.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirmed.payment_intent_id,
        status="requires_action",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirmed.client_secret,
        order_id_metadata=str(confirmed.order_id),
    )
    action_session = await payment_svc.get_customer_order_payment_session(
        user_id=user_id,
        order_id=confirmed.order_id,
    )
    assert action_session.stripe_status == "requires_action"
    assert action_session.client_secret == confirmed.client_secret

    # 2. Another customer is rejected as ORDER_NOT_FOUND
    with pytest.raises(NotFoundError) as idor_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=uuid4(),
            order_id=confirmed.order_id,
        )
    assert idor_exc.value.code == "ORDER_NOT_FOUND"

    # 3. Already succeeded / processing intent instructs client to sync instead of exposing secret
    gateway.intents[confirmed.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirmed.payment_intent_id,
        status="processing",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirmed.client_secret,
        order_id_metadata=str(confirmed.order_id),
    )
    with pytest.raises(ConflictError) as proc_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert proc_exc.value.code == "PAYMENT_STATUS_CONVERGE_REQUIRED"

    # 4. Canceled or missing client_secret intent is unusable
    gateway.intents[confirmed.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirmed.payment_intent_id,
        status="canceled",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirmed.client_secret,
        order_id_metadata=str(confirmed.order_id),
    )
    with pytest.raises(ConflictError) as canceled_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert canceled_exc.value.code == "PAYMENT_SESSION_UNUSABLE"

    # 5. Inactive reservation prevents retrying expired hold
    gateway.intents[confirmed.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=confirmed.payment_intent_id,
        status="requires_payment_method",
        amount_cents=expected_cents,
        currency="EUR",
        client_secret=confirmed.client_secret,
        order_id_metadata=str(confirmed.order_id),
    )
    for res in state.stock_reservations:
        if res.order_id == confirmed.order_id:
            res.status = StockReservationStatus.EXPIRED.value
    with pytest.raises(ConflictError) as exp_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert exp_exc.value.code == "RESERVATION_NOT_ACTIVE"

    # 6. Non-PENDING_PAYMENT order rejected
    state.orders[confirmed.order_id].status = OrderStatus.CONFIRMED.value
    with pytest.raises(ConflictError) as state_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert state_exc.value.code == "ORDER_NOT_PENDING_PAYMENT"


@pytest.mark.unit
async def test_get_customer_order_payment_session_validates_complete_active_reservations() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, prod_a_id, prod_b_id = _seed_checkout_world(state)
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

    confirmed = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="pay-session-coverage-1",
    )
    order_res = [r for r in state.stock_reservations if r.order_id == confirmed.order_id]
    assert {r.product_id for r in order_res} == {prod_a_id, prod_b_id}

    # 1. Partial quantity reservation -> rejected
    orig_qty_a = next(r.qty for r in order_res if r.product_id == prod_a_id)
    for r in order_res:
        if r.product_id == prod_a_id:
            r.qty = orig_qty_a - Decimal("1.000")
    with pytest.raises(ConflictError) as partial_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert partial_exc.value.code == "RESERVATION_NOT_ACTIVE"
    for r in order_res:
        if r.product_id == prod_a_id:
            r.qty = orig_qty_a

    # 2. Mixed active and expired reservations -> rejected
    for r in order_res:
        if r.product_id == prod_b_id:
            r.expires_at = now - timedelta(seconds=1)
    with pytest.raises(ConflictError) as mixed_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert mixed_exc.value.code == "RESERVATION_NOT_ACTIVE"
    for r in order_res:
        if r.product_id == prod_b_id:
            r.expires_at = now + timedelta(minutes=15)

    # 3. Missing reservation for one product -> rejected
    state.stock_reservations = [
        r
        for r in state.stock_reservations
        if not (r.order_id == confirmed.order_id and r.product_id == prod_b_id)
    ]
    with pytest.raises(ConflictError) as missing_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert missing_exc.value.code == "RESERVATION_NOT_ACTIVE"

    # 4. No reservations at all -> rejected
    state.stock_reservations = [
        r for r in state.stock_reservations if r.order_id != confirmed.order_id
    ]
    with pytest.raises(ConflictError) as empty_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert empty_exc.value.code == "RESERVATION_NOT_ACTIVE"


@pytest.mark.unit
async def test_get_customer_order_payment_session_revalidates_after_stripe_races() -> None:
    class _BarrierSessionGateway(_MockStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.pause_next = False

        async def retrieve_payment_intent(
            self, *, payment_intent_id: str
        ) -> StripePaymentIntentSnapshot | None:
            if self.pause_next:
                self.pause_next = False
                self.entered.set()
                await self.release.wait()
            return await super().retrieve_payment_intent(payment_intent_id=payment_intent_id)

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, prod_a_id, _pb = _seed_checkout_world(state)
    gateway = _BarrierSessionGateway()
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

    c1 = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="session-race-1",
    )

    # Race 1: Reservations expire while Stripe retrieve_payment_intent is in flight
    gateway.pause_next = True
    task1 = asyncio.create_task(
        payment_svc.get_customer_order_payment_session(user_id=user_id, order_id=c1.order_id)
    )
    await gateway.entered.wait()
    state.now = now + timedelta(minutes=20)
    gateway.release.set()
    with pytest.raises(ConflictError) as exp_race:
        await task1
    assert exp_race.value.code == "RESERVATION_NOT_ACTIVE"

    # Race 2: Order is cancelled while Stripe retrieve_payment_intent is in flight
    from app.modules.cart.models import CartItemModel
    from app.modules.customers.models import SubstitutionPreference

    cart = next(iter(state.carts.values()))
    state.cart_items[(cart.id, prod_a_id)] = CartItemModel(
        id=uuid4(),
        cart_id=cart.id,
        product_id=prod_a_id,
        quantity=Decimal("2.000"),
        substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        unit_price_snapshot_eur=state.products[prod_a_id].unit_price_incl_vat,
        deposit_snapshot_eur=state.products[prod_a_id].deposit_amount_eur,
        tax_rate_snapshot=Decimal("0.0000"),
    )
    c2 = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="session-race-2",
    )
    gateway.entered.clear()
    gateway.release.clear()
    gateway.pause_next = True
    task2 = asyncio.create_task(
        payment_svc.get_customer_order_payment_session(user_id=user_id, order_id=c2.order_id)
    )
    await gateway.entered.wait()
    state.orders[c2.order_id].status = OrderStatus.CANCELLED.value
    state.payments[c2.order_id].status = PaymentStatus.CANCELLED.value
    gateway.release.set()
    with pytest.raises(ConflictError) as cancel_race:
        await task2
    assert cancel_race.value.code == "ORDER_NOT_PENDING_PAYMENT"


@pytest.mark.unit
async def test_pending_refund_recovery_converges_and_quarantines_without_duplicates() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, _pa, _pb = _seed_checkout_world(state)
    gateway = _MockStripeGateway()
    gateway.initiate_mode = "succeeded"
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

    c1 = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="pending-rec-1",
    )
    p1 = state.payments[c1.order_id]
    p1.amount_captured = c1.total_amount
    p1.status = PaymentStatus.SUCCEEDED.value
    state.orders[c1.order_id].status = OrderStatus.CANCELLED.value

    # 1. Pending refund with stored stripe_refund_id polls retrieve_refund (never create_refund)
    pending_cancel_ref_id = uuid4()
    stripe_pending_id = "re_pending_cancel_1"
    state.refunds.append(
        RefundModel(
            id=pending_cancel_ref_id,
            payment_id=p1.id,
            order_id=c1.order_id,
            stripe_refund_id=stripe_pending_id,
            amount=c1.total_amount,
            reason="CUSTOMER_SELF_CANCEL",
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=user_id,
            created_at=now - timedelta(minutes=5),
        )
    )
    gateway.refunds[stripe_pending_id] = StripeRefundSnapshot(
        stripe_refund_id=stripe_pending_id,
        payment_intent_id=c1.payment_intent_id,
        status="pending",
        amount_cents=to_stripe_cents(c1.total_amount),
        currency="EUR",
        idempotency_key_metadata=f"refund_{pending_cancel_ref_id}",
    )
    s1 = await payment_svc.recover_stale_payments()
    assert s1.reconciled_pending_refunds == 0
    assert gateway.refund_calls == 0
    assert gateway.retrieve_refund_calls == 1
    assert p1.amount_refunded == Decimal("0.00")
    assert not any(j.dedupe_key == f"order_cancelled:{c1.order_id}" for j in state.outbox_jobs)

    # Stripe converges asynchronously to succeeded (lost webhook scenario)
    gateway.refunds[stripe_pending_id] = StripeRefundSnapshot(
        stripe_refund_id=stripe_pending_id,
        payment_intent_id=c1.payment_intent_id,
        status="succeeded",
        amount_cents=to_stripe_cents(c1.total_amount),
        currency="EUR",
        idempotency_key_metadata=f"refund_{pending_cancel_ref_id}",
    )
    s2 = await payment_svc.recover_stale_payments()
    assert s2.reconciled_pending_refunds == 1
    assert gateway.refund_calls == 0
    assert gateway.retrieve_refund_calls == 2
    assert p1.amount_refunded == c1.total_amount
    assert p1.status == PaymentStatus.REFUNDED.value
    cancel_emails = [
        j for j in state.outbox_jobs if j.dedupe_key == f"order_cancelled:{c1.order_id}"
    ]
    assert len(cancel_emails) == 1
    assert cancel_emails[0].payload["event"] == "ORDER_CANCELLED"

    # 2. Ambiguous create_refund timeout (stripe_refund_id=None, Stripe recorded metadata key)
    p1.status = PaymentStatus.PARTIALLY_REFUNDED.value
    p1.amount_captured = c1.total_amount + Decimal("5.00")
    ambig_ref_id = uuid4()
    ambig_amt = Decimal("5.00")
    ambig_key = f"refund_{ambig_ref_id}"
    state.refunds.append(
        RefundModel(
            id=ambig_ref_id,
            payment_id=p1.id,
            order_id=c1.order_id,
            stripe_refund_id=None,
            amount=ambig_amt,
            reason="PICKING_ADJUSTMENT",
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=user_id,
            created_at=now - timedelta(minutes=5),
        )
    )
    gateway.refunds_by_idempotency_key[ambig_key] = StripeRefundSnapshot(
        stripe_refund_id="re_already_in_stripe",
        payment_intent_id=c1.payment_intent_id,
        status="succeeded",
        amount_cents=to_stripe_cents(ambig_amt),
        currency="EUR",
        idempotency_key_metadata=ambig_key,
    )
    s3 = await payment_svc.recover_stale_payments()
    assert s3.reconciled_pending_refunds == 1
    assert gateway.refund_calls == 0
    assert gateway.find_refund_by_idempotency_calls == 1
    adj_emails = [
        j for j in state.outbox_jobs if j.dedupe_key == f"picking_adjustment_refund:{c1.order_id}"
    ]
    assert len(adj_emails) == 1
    assert adj_emails[0].payload["event"] == "ORDER_ADJUSTMENT_REFUND"

    # 3. Stored stripe_refund_id returning failed marks FAILED without touching totals/emails
    failed_ref_id = uuid4()
    state.refunds.append(
        RefundModel(
            id=failed_ref_id,
            payment_id=p1.id,
            order_id=c1.order_id,
            stripe_refund_id="re_later_failed",
            amount=Decimal("2.00"),
            reason="PICKING_ADJUSTMENT",
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=user_id,
            created_at=now - timedelta(minutes=5),
        )
    )
    gateway.refunds["re_later_failed"] = StripeRefundSnapshot(
        stripe_refund_id="re_later_failed",
        payment_intent_id=c1.payment_intent_id,
        status="failed",
        amount_cents=200,
        currency="EUR",
    )
    s4 = await payment_svc.recover_stale_payments()
    assert s4.failed_pending_refunds == 1
    assert next(r for r in state.refunds if r.id == failed_ref_id).status == "FAILED"
    assert p1.amount_refunded == c1.total_amount + ambig_amt

    # 4. AMOUNT_MISMATCH quarantines pending row so subsequent recoveries do not retry Stripe
    mismatch_ref_id = uuid4()
    state.refunds.append(
        RefundModel(
            id=mismatch_ref_id,
            payment_id=p1.id,
            order_id=c1.order_id,
            stripe_refund_id="re_wrong_amount",
            amount=Decimal("3.00"),
            reason="PICKING_ADJUSTMENT",
            status=RefundStatus.PENDING.value,
            initiated_by_user_id=user_id,
            created_at=now - timedelta(minutes=5),
        )
    )
    gateway.refunds["re_wrong_amount"] = StripeRefundSnapshot(
        stripe_refund_id="re_wrong_amount",
        payment_intent_id=c1.payment_intent_id,
        status="succeeded",
        amount_cents=250,
        currency="EUR",
    )
    calls_before_mismatch = gateway.retrieve_refund_calls
    s5 = await payment_svc.recover_stale_payments()
    assert s5.reconciled_pending_refunds == 0
    assert s5.preserved_uncertain == 1
    assert gateway.retrieve_refund_calls == calls_before_mismatch + 1
    mm_row = next(r for r in state.refunds if r.id == mismatch_ref_id)
    assert mm_row.status == RefundStatus.PENDING.value
    assert mm_row.locked_by == "quarantine:amount_mismatch"

    # Subsequent recovery pass ignores quarantined row completely (0 calls)
    s6 = await payment_svc.recover_stale_payments()
    assert s6.reconciled_pending_refunds == 0
    assert gateway.retrieve_refund_calls == calls_before_mismatch + 1
    assert gateway.refund_calls == 0


@pytest.mark.unit
async def test_payment_session_phase3_locks_reservations_and_rejects_orphans() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _addr, _deliv, coll_slot_id, prod_a_id, prod_b_id = _seed_checkout_world(state)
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

    confirmed = await checkout_svc.confirm_checkout(
        user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="pay-session-locks-1",
    )
    state.lock_trace.clear()

    session = await payment_svc.get_customer_order_payment_session(
        user_id=user_id,
        order_id=confirmed.order_id,
    )
    assert session.order_id == confirmed.order_id
    expected_res_locks = [f"lock_reservation:{pid}" for pid in sorted([prod_a_id, prod_b_id])]
    assert state.lock_trace == ["lock_order", *expected_res_locks]

    # Orphaned reservation row for a product not in order_items fails closed
    state.stock_reservations.append(
        StockReservationModel(
            id=uuid4(),
            order_id=confirmed.order_id,
            product_id=uuid4(),
            qty=Decimal("1.000"),
            status=StockReservationStatus.ACTIVE.value,
            expires_at=now + timedelta(minutes=15),
            created_at=now,
        )
    )
    with pytest.raises(ConflictError) as orphan_exc:
        await payment_svc.get_customer_order_payment_session(
            user_id=user_id,
            order_id=confirmed.order_id,
        )
    assert orphan_exc.value.code == "RESERVATION_NOT_ACTIVE"


@pytest.mark.unit
async def test_stripe_http_gateway_refund_retrieval_and_paginated_idempotency_lookup() -> None:
    pi_id = "pi_http_refund_1"
    target_key = "refund_target_key"
    requests_seen: list[tuple[str, str, dict[str, str]]] = []
    mode = "normal"

    def _handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        requests_seen.append((request.method, request.url.path, params))
        if request.method == "GET" and request.url.path == "/v1/refunds/re_found":
            return httpx.Response(
                200,
                json={
                    "id": "re_found",
                    "payment_intent": pi_id,
                    "status": "succeeded",
                    "amount": 1250,
                    "currency": "eur",
                    "created": 1_765_000_000,
                    "metadata": {"idempotency_key": target_key},
                },
            )
        if request.method == "GET" and request.url.path == "/v1/refunds/re_404":
            return httpx.Response(404, json={"error": {"code": "resource_missing"}})
        if request.method == "GET" and request.url.path == "/v1/refunds/re_503":
            return httpx.Response(503, json={"error": {"message": "unavailable"}})
        if request.method == "GET" and request.url.path == "/v1/refunds/re_incomplete":
            return httpx.Response(200, json={"id": "re_incomplete", "status": "succeeded"})
        if request.method == "GET" and request.url.path == "/v1/refunds":
            cursor = params.get("starting_after")
            if mode == "http_500":
                return httpx.Response(500, json={"error": {"message": "server error"}})
            if mode == "stuck_cursor":
                if cursor is None:
                    return httpx.Response(
                        200,
                        json={
                            "has_more": True,
                            "data": [
                                {
                                    "id": "re_page1",
                                    "payment_intent": pi_id,
                                    "status": "succeeded",
                                    "amount": 500,
                                    "currency": "eur",
                                    "metadata": {"idempotency_key": "other"},
                                }
                            ],
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "has_more": True,
                        "data": [
                            {
                                "id": "re_page1",
                                "payment_intent": pi_id,
                                "status": "succeeded",
                                "amount": 500,
                                "currency": "eur",
                                "metadata": {"idempotency_key": "other"},
                            }
                        ],
                    },
                )
            if mode == "duplicate":
                if cursor is None:
                    return httpx.Response(
                        200,
                        json={
                            "has_more": True,
                            "data": [
                                {
                                    "id": "re_dup_1",
                                    "payment_intent": pi_id,
                                    "status": "succeeded",
                                    "amount": 1000,
                                    "currency": "eur",
                                    "metadata": {"idempotency_key": target_key},
                                }
                            ],
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "has_more": False,
                        "data": [
                            {
                                "id": "re_dup_2",
                                "payment_intent": pi_id,
                                "status": "succeeded",
                                "amount": 1000,
                                "currency": "eur",
                                "metadata": {"idempotency_key": target_key},
                            }
                        ],
                    },
                )
            if cursor is None:
                return httpx.Response(
                    200,
                    json={
                        "has_more": True,
                        "data": [
                            {
                                "id": "re_page1",
                                "payment_intent": pi_id,
                                "status": "succeeded",
                                "amount": 500,
                                "currency": "eur",
                                "metadata": {"idempotency_key": "other_key"},
                            }
                        ],
                    },
                )
            if cursor == "re_page1":
                return httpx.Response(
                    200,
                    json={
                        "has_more": False,
                        "data": [
                            {
                                "id": "re_page2_target",
                                "payment_intent": pi_id,
                                "status": "succeeded",
                                "amount": 1250,
                                "currency": "eur",
                                "metadata": {"idempotency_key": target_key},
                            }
                        ],
                    },
                )
        return httpx.Response(500, json={})

    gw = StripeHttpPaymentGateway(
        secret_key="sk_test_123",
        transport=httpx.MockTransport(_handler),
    )

    retrieved = await gw.retrieve_refund(refund_id="re_found")
    assert retrieved is not None
    assert retrieved.stripe_refund_id == "re_found"
    assert retrieved.amount_cents == 1250
    assert retrieved.currency == "EUR"
    assert retrieved.idempotency_key_metadata == target_key

    assert await gw.retrieve_refund(refund_id="re_404") is None

    with pytest.raises(ExternalServiceUnavailableError) as err503:
        await gw.retrieve_refund(refund_id="re_503")
    assert err503.value.code == "PAYMENT_STATUS_UNCERTAIN"

    with pytest.raises(ExternalServiceUnavailableError) as err_inc:
        await gw.retrieve_refund(refund_id="re_incomplete")
    assert err_inc.value.code == "PAYMENT_STATUS_UNCERTAIN"

    found = await gw.find_refund_by_idempotency_key(
        payment_intent_id=pi_id,
        idempotency_key=target_key,
    )
    assert found is not None
    assert found.stripe_refund_id == "re_page2_target"
    assert requests_seen[-1][2]["starting_after"] == "re_page1"

    mode = "duplicate"
    with pytest.raises(ExternalServiceUnavailableError) as err_dup:
        await gw.find_refund_by_idempotency_key(
            payment_intent_id=pi_id,
            idempotency_key=target_key,
        )
    assert err_dup.value.code == "REFUND_VERIFICATION_MISMATCH"

    mode = "stuck_cursor"
    with pytest.raises(ExternalServiceUnavailableError) as err_cursor:
        await gw.find_refund_by_idempotency_key(
            payment_intent_id=pi_id,
            idempotency_key=target_key,
        )
    assert err_cursor.value.code == "PAYMENT_STATUS_UNCERTAIN"

    mode = "http_500"
    with pytest.raises(ExternalServiceUnavailableError) as err_list_500:
        await gw.find_refund_by_idempotency_key(
            payment_intent_id=pi_id,
            idempotency_key=target_key,
        )
    assert err_list_500.value.code == "PAYMENT_STATUS_UNCERTAIN"
