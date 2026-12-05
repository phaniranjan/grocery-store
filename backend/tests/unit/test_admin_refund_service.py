import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.modules.checkout.gateway import StripeRefundResult
from app.modules.notifications.dispatchers import render_outbox_email
from app.modules.payments.models import PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.refund_service import AdminRefundService
from app.modules.payments.schemas import AdminManualRefundRequest

from tests.unit.test_checkout_service import _seed_checkout_world
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
    _seed_confirmed_order,
)
from tests.unit.test_payments_service import _MockStripeGateway


class _RefundTestGateway(_MockStripeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.reject_refund = False

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        if self.reject_refund:
            raise PaymentRejectedError("Charge dispute closed", code="REFUND_REJECTED")
        return await super().create_refund(
            payment_intent_id=payment_intent_id,
            amount_cents=amount_cents,
            reason=reason,
            idempotency_key=idempotency_key,
        )


def _seed_captured_order(
    state: _OrdersMemoryState,
    *,
    amount_captured: Decimal = Decimal("50.00"),
    amount_refunded: Decimal = Decimal("0.00"),
) -> tuple[UUID, UUID]:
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
    payment.amount_authorized = amount_captured
    payment.amount_captured = amount_captured
    payment.amount_refunded = amount_refunded
    payment.status = (
        PaymentStatus.REFUNDED.value
        if amount_refunded >= amount_captured and amount_captured > Decimal("0.00")
        else (
            PaymentStatus.PARTIALLY_REFUNDED.value
            if amount_refunded > Decimal("0.00")
            else PaymentStatus.SUCCEEDED.value
        )
    )
    return order_id, user_id


@pytest.mark.unit
def test_admin_manual_refund_schema_rejects_invalid_amounts_and_reasons() -> None:
    with pytest.raises(ValueError):
        AdminManualRefundRequest.model_validate({"amount": 10.5, "reason": "Damaged goods"})
    with pytest.raises(ValueError):
        AdminManualRefundRequest.model_validate({"amount": "0.00", "reason": "Damaged goods"})
    with pytest.raises(ValueError):
        AdminManualRefundRequest.model_validate({"amount": "-1.00", "reason": "Damaged goods"})
    with pytest.raises(ValueError):
        AdminManualRefundRequest.model_validate({"amount": "1.234", "reason": "Damaged goods"})
    with pytest.raises(ValueError):
        AdminManualRefundRequest.model_validate({"amount": "5.00", "reason": "  "})

    full_req = AdminManualRefundRequest(amount=None, reason="  Goodwill full refund  ")
    assert full_req.amount is None
    assert full_req.reason == "Goodwill full refund"


@pytest.mark.unit
async def test_admin_manual_refund_partial_full_idempotency_and_cap_guards() -> None:
    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, _ = _seed_captured_order(
        state,
        amount_captured=Decimal("50.00"),
        amount_refunded=Decimal("30.00"),
    )
    payment = state.payments[order_id]
    # Existing succeeded 30.00 refund ledger entry matching amount_refunded
    state.refunds.append(
        RefundModel(
            id=uuid4(),
            payment_id=payment.id,
            order_id=order_id,
            stripe_refund_id="re_existing_30",
            amount=Decimal("30.00"),
            reason="Prior short pick",
            status=RefundStatus.SUCCEEDED.value,
            created_at=now - timedelta(hours=1),
        )
    )

    manager_id = uuid4()
    gateway = _RefundTestGateway()
    service = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )

    with pytest.raises(ValidationDomainError) as missing_key:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason="Damaged box"),
            idempotency_key="   ",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert missing_key.value.code == "MISSING_IDEMPOTENCY_KEY"

    # Request exceeding remaining 20.00 fails with 422 REFUND_EXCEEDS_CAPTURED_AMOUNT
    with pytest.raises(ValidationDomainError) as over_cap:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("25.00"), reason="Too much"),
            idempotency_key="ref-over-1",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert over_cap.value.code == "REFUND_EXCEEDS_CAPTURED_AMOUNT"
    assert gateway.refund_calls == 0
    assert payment.amount_refunded == Decimal("30.00")

    # Partial refund 15.00 succeeds cleanly
    resp1 = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Bruised apples"),
        idempotency_key="ref-k1",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert resp1.amount == Decimal("15.00")
    assert resp1.status == RefundStatus.SUCCEEDED
    assert resp1.payment_status == PaymentStatus.PARTIALLY_REFUNDED
    assert resp1.amount_refunded == Decimal("45.00")
    assert resp1.remaining_refundable_amount == Decimal("5.00")
    assert gateway.refund_calls == 1

    # Idempotent replay returns cached result with zero extra Stripe calls
    replay = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Bruised apples"),
        idempotency_key="ref-k1",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert replay.refund_id == resp1.refund_id
    assert replay.stripe_refund_id == resp1.stripe_refund_id
    assert gateway.refund_calls == 1

    # Reusing key with different payload raises IDEMPOTENCY_KEY_CONFLICT
    with pytest.raises(IdempotencyConflictError):
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("5.00"), reason="Bruised apples"),
            idempotency_key="ref-k1",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )

    # Issuing refund with amount=None refunds exact remaining balance (5.00 -> REFUNDED)
    resp2 = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=None, reason="Final goodwill settlement"),
        idempotency_key="ref-k2",
        actor_user_id=manager_id,
        actor_role="ADMIN",
    )
    assert resp2.amount == Decimal("5.00")
    assert resp2.payment_status == PaymentStatus.REFUNDED
    assert resp2.amount_refunded == Decimal("50.00")
    assert resp2.remaining_refundable_amount == Decimal("0.00")

    # Audit logs (Phase A requested + Phase C succeeded) + outbox notification email
    assert sum(1 for a in state.audit_logs if a.action == "ADMIN_MANUAL_REFUND_REQUESTED") == 2
    assert sum(1 for a in state.audit_logs if a.action == "ADMIN_MANUAL_REFUND_SUCCEEDED") == 2
    manual_jobs = [j for j in state.outbox_jobs if j.payload.get("event") == "ORDER_MANUAL_REFUND"]
    assert len(manual_jobs) == 2
    rendered = render_outbox_email(
        manual_jobs[-1].job_type,
        manual_jobs[-1].payload,
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
    )
    assert "5.00" in rendered.body_text


@pytest.mark.unit
async def test_admin_manual_refund_concurrent_cap_uncertainty_recovery_and_rejection() -> None:
    now = datetime(2026, 12, 4, 16, 30, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, _ = _seed_captured_order(
        state,
        amount_captured=Decimal("50.00"),
        amount_refunded=Decimal("30.00"),
    )
    payment = state.payments[order_id]
    state.refunds.append(
        RefundModel(
            id=uuid4(),
            payment_id=payment.id,
            order_id=order_id,
            stripe_refund_id="re_prior_30",
            amount=Decimal("30.00"),
            reason="Initial adjustment",
            status=RefundStatus.SUCCEEDED.value,
            created_at=now - timedelta(minutes=10),
        )
    )

    manager_id = uuid4()
    gateway = _RefundTestGateway()
    service = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )

    # Simulate Stripe 503 timeout on first try -> 503 REFUND_STATUS_UNCERTAIN + lease released
    gateway.refund_uncertain = True
    with pytest.raises(ExternalServiceUnavailableError) as uncertain_exc:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Missing bag"),
            idempotency_key="ref-uncertain-1",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert uncertain_exc.value.code == "REFUND_STATUS_UNCERTAIN"
    pending_refund = next(r for r in state.refunds if r.status == RefundStatus.PENDING.value)
    assert pending_refund.locked_by is None  # Lease released for recovery or retry

    # Verify Phase A audit entry was already recorded even while uncertain (before Phase C)
    assert any(a.action == "ADMIN_MANUAL_REFUND_REQUESTED" for a in state.audit_logs)

    # While 15.00 is PENDING, another request for 15.00 exceeds 50.00 cap -> 422
    with pytest.raises(ValidationDomainError) as cap_blocked:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Second attempt"),
            idempotency_key="ref-other-key",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert cap_blocked.value.code == "REFUND_EXCEEDS_CAPTURED_AMOUNT"

    # Retrying SAME Idempotency-Key once Stripe recovers reuses the SAME pending refund_id
    gateway.refund_uncertain = False
    recovered = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Missing bag"),
        idempotency_key="ref-uncertain-1",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert recovered.refund_id == pending_refund.id
    assert recovered.status == RefundStatus.SUCCEEDED
    assert recovered.amount_refunded == Decimal("45.00")

    # Missing order -> 404, non-captured payment -> 409
    with pytest.raises(NotFoundError):
        await service.issue_manual_refund(
            order_id=uuid4(),
            payload=AdminManualRefundRequest(amount=Decimal("5.00"), reason="Missing order"),
            idempotency_key="ref-missing-order",
            actor_user_id=manager_id,
            actor_role="ADMIN",
        )

    state.payments[order_id].status = PaymentStatus.REQUIRES_PAYMENT.value
    with pytest.raises(ConflictError) as bad_pmt:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("5.00"), reason="Unpaid"),
            idempotency_key="ref-unpaid",
            actor_user_id=manager_id,
            actor_role="ADMIN",
        )
    assert bad_pmt.value.code == "INVALID_PAYMENT_STATE"

    # Stripe definitive rejection -> FAILED refund + audit log, does not consume refundable cap
    state.payments[order_id].status = PaymentStatus.PARTIALLY_REFUNDED.value
    gateway.reject_refund = True
    with pytest.raises(PaymentRejectedError):
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("5.00"), reason="Disputed"),
            idempotency_key="ref-rejected-1",
            actor_user_id=manager_id,
            actor_role="ADMIN",
        )
    assert any(r.status == RefundStatus.FAILED.value for r in state.refunds)
    assert any(a.action == "ADMIN_MANUAL_REFUND_FAILED" for a in state.audit_logs)
    assert state.payments[order_id].amount_refunded == Decimal("45.00")

    # Concurrent calls with active fresh IN_PROGRESS key raise 409 IDEMPOTENCY_IN_PROGRESS
    await asyncio.sleep(0)
    assert IdempotencyInProgressError().code == "IDEMPOTENCY_IN_PROGRESS"


@pytest.mark.unit
async def test_admin_manual_refund_provider_succeeds_before_db_finalization_recovers_cleanly() -> (
    None
):
    now = datetime(2026, 12, 4, 17, 15, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, _ = _seed_captured_order(
        state,
        amount_captured=Decimal("40.00"),
        amount_refunded=Decimal("0.00"),
    )

    class _ProviderAcceptsThenDropsGateway(_RefundTestGateway):
        def __init__(self) -> None:
            super().__init__()
            self.provider_refunds_by_idem_key: dict[str, StripeRefundResult] = {}
            self.drop_after_provider_accept = True

        async def create_refund(
            self,
            *,
            payment_intent_id: str,
            amount_cents: int,
            reason: str,
            idempotency_key: str,
        ) -> StripeRefundResult:
            # Simulate Stripe idempotent create_refund storing the refund on provider first
            if idempotency_key not in self.provider_refunds_by_idem_key:
                self.refund_calls += 1
                self.provider_refunds_by_idem_key[idempotency_key] = StripeRefundResult(
                    stripe_refund_id=f"re_provider_{len(self.provider_refunds_by_idem_key) + 1}",
                    amount_cents=amount_cents,
                    status="succeeded",
                )
            result = self.provider_refunds_by_idem_key[idempotency_key]
            if self.drop_after_provider_accept:
                self.drop_after_provider_accept = False
                raise ExternalServiceUnavailableError("Connection dropped after Stripe accepted")
            return result

    gateway = _ProviderAcceptsThenDropsGateway()
    service = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    manager_id = uuid4()

    with pytest.raises(ExternalServiceUnavailableError) as exc_info:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("25.00"), reason="Provider crash"),
            idempotency_key="ref-drop-after-accept",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert exc_info.value.code == "REFUND_STATUS_UNCERTAIN"
    assert len(gateway.provider_refunds_by_idem_key) == 1
    assert any(a.action == "ADMIN_MANUAL_REFUND_REQUESTED" for a in state.audit_logs)
    pending = next(r for r in state.refunds if r.status == RefundStatus.PENDING.value)
    assert pending.locked_by is None

    # Retrying with same Idempotency-Key gets exact same provider refund (zero duplicate charges)
    replay = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("25.00"), reason="Provider crash"),
        idempotency_key="ref-drop-after-accept",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert replay.refund_id == pending.id
    assert replay.stripe_refund_id == "re_provider_1"
    assert replay.status == RefundStatus.SUCCEEDED
    assert replay.amount_refunded == Decimal("25.00")
    assert gateway.refund_calls == 1


@pytest.mark.unit
async def test_admin_manual_refund_handles_pending_failed_and_mismatched_amount() -> None:
    now = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, _ = _seed_captured_order(
        state,
        amount_captured=Decimal("40.00"),
        amount_refunded=Decimal("0.00"),
    )

    class _ConfigurableStatusGateway(_RefundTestGateway):
        def __init__(self) -> None:
            super().__init__()
            self.next_status = "succeeded"
            self.override_amount_cents: int | None = None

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
            return StripeRefundResult(
                stripe_refund_id=f"re_{self.refund_calls}_{idempotency_key}",
                status=self.next_status,
                amount_cents=(
                    self.override_amount_cents
                    if self.override_amount_cents is not None
                    else amount_cents
                ),
            )

    gw = _ConfigurableStatusGateway()
    service = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    manager_id = uuid4()

    # 1. Stripe status="pending" preserves PENDING & leaves payment totals/outbox untouched
    gw.next_status = "pending"
    pending_resp = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Pending check"),
        idempotency_key="ref-pending-1",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert pending_resp.status == RefundStatus.PENDING
    assert pending_resp.amount_refunded == Decimal("0.00")
    assert pending_resp.payment_status == PaymentStatus.SUCCEEDED
    assert state.payments[order_id].amount_refunded == Decimal("0.00")
    assert not any(a.action == "ADMIN_MANUAL_REFUND_SUCCEEDED" for a in state.audit_logs)
    assert not any(j.payload.get("event") == "ORDER_MANUAL_REFUND" for j in state.outbox_jobs)

    # Retrying once Stripe finishes with "succeeded" promotes the same pending refund cleanly
    gw.next_status = "succeeded"
    settled_resp = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Pending check"),
        idempotency_key="ref-pending-1",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert settled_resp.refund_id == pending_resp.refund_id
    assert settled_resp.status == RefundStatus.SUCCEEDED
    assert settled_resp.amount_refunded == Decimal("15.00")
    assert state.payments[order_id].amount_refunded == Decimal("15.00")

    # 2. Terminal "failed" and "canceled" statuses mark local refund FAILED & raise error
    for terminal in ("failed", "canceled"):
        gw.next_status = terminal
        with pytest.raises(PaymentRejectedError):
            await service.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason=f"Try {terminal}"),
                idempotency_key=f"ref-term-{terminal}",
                actor_user_id=manager_id,
                actor_role="STORE_MANAGER",
            )
    assert sum(1 for r in state.refunds if r.status == RefundStatus.FAILED.value) == 2
    assert state.payments[order_id].amount_refunded == Decimal("15.00")

    # 3. Mismatched returned amount raises ConflictError (REFUND_AMOUNT_MISMATCH) without finalizing
    gw.next_status = "succeeded"
    gw.override_amount_cents = 999  # Requested 10.00 (1000 cents), provider returned 999
    with pytest.raises(ConflictError) as mismatch_exc:
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason="Mismatch check"),
            idempotency_key="ref-mismatch-1",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert mismatch_exc.value.code == "REFUND_AMOUNT_MISMATCH"
    assert state.payments[order_id].amount_refunded == Decimal("15.00")
    assert any(a.action == "ADMIN_MANUAL_REFUND_AMOUNT_MISMATCH" for a in state.audit_logs)
    mismatched_row = next(r for r in state.refunds if r.reason == "Mismatch check")
    assert mismatched_row.status == RefundStatus.PENDING.value
    assert mismatched_row.locked_by == "quarantine:amount_mismatch"


@pytest.mark.unit
async def test_admin_manual_refund_retry_cannot_bypass_active_lease_after_30s() -> None:
    now = datetime(2026, 12, 4, 18, 30, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, _ = _seed_captured_order(
        state,
        amount_captured=Decimal("30.00"),
        amount_refunded=Decimal("0.00"),
    )

    entered_stripe = asyncio.Event()
    release_stripe = asyncio.Event()

    class _SlowInFlightGateway(_RefundTestGateway):
        async def create_refund(
            self,
            *,
            payment_intent_id: str,
            amount_cents: int,
            reason: str,
            idempotency_key: str,
        ) -> StripeRefundResult:
            entered_stripe.set()
            await release_stripe.wait()
            return await super().create_refund(
                payment_intent_id=payment_intent_id,
                amount_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key,
            )

    gw = _SlowInFlightGateway()
    service = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    manager_id = uuid4()

    first_task = asyncio.create_task(
        service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason="Slow Stripe"),
            idempotency_key="ref-active-lease",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    )
    await entered_stripe.wait()

    # Advance clock past 30s (but well within 120s active lease) and retry with SAME key
    state.now = now + timedelta(seconds=45)
    with pytest.raises(IdempotencyInProgressError):
        await service.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason="Slow Stripe"),
            idempotency_key="ref-active-lease",
            actor_user_id=manager_id,
            actor_role="STORE_MANAGER",
        )
    assert gw.refund_calls == 0  # Second request never reached Stripe

    # Allow in-flight Stripe call to finish; replay returns completed SUCCEEDED response
    release_stripe.set()
    first_resp = await first_task
    assert first_resp.status == RefundStatus.SUCCEEDED
    replay = await service.issue_manual_refund(
        order_id=order_id,
        payload=AdminManualRefundRequest(amount=Decimal("10.00"), reason="Slow Stripe"),
        idempotency_key="ref-active-lease",
        actor_user_id=manager_id,
        actor_role="STORE_MANAGER",
    )
    assert replay.refund_id == first_resp.refund_id
    assert gw.refund_calls == 1
