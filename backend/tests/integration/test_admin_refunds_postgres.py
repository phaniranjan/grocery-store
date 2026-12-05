import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ExternalServiceUnavailableError, ValidationDomainError
from app.core.money import to_stripe_cents
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import (
    StripePaymentIntentSnapshot,
    StripeRefundResult,
    StripeRefundSnapshot,
)
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.payments.models import PaymentStatus, RefundStatus
from app.modules.payments.refund_service import AdminRefundService
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from app.modules.payments.schemas import AdminManualRefundRequest
from app.modules.payments.service import PaymentLifecycleService
from app.modules.payments.transitions import confirm_pending_order_payment
from app.modules.slots.models import FulfilmentType
from sqlalchemy import text

from tests.integration.test_orders_postgres import _PostgresOrdersGateway, _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


class _ConcurrentPostgresRefundGateway(_PostgresOrdersGateway):
    def __init__(self) -> None:
        super().__init__()
        self.slow_delay_seconds = 0.0
        self.fail_after_provider_accept_once = False
        self.recorded_refund_keys: list[str] = []
        self.provider_refunds_by_key: dict[str, StripeRefundResult] = {}

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        if self.slow_delay_seconds > 0:
            await asyncio.sleep(self.slow_delay_seconds)
        if idempotency_key not in self.provider_refunds_by_key:
            result = await super().create_refund(
                payment_intent_id=payment_intent_id,
                amount_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key,
            )
            self.provider_refunds_by_key[idempotency_key] = result
            self.recorded_refund_keys.append(idempotency_key)
        else:
            result = self.provider_refunds_by_key[idempotency_key]
        if self.fail_after_provider_accept_once:
            self.fail_after_provider_accept_once = False
            raise ExternalServiceUnavailableError("Simulated network drop after Stripe accepted")
        return result


@pytest.fixture
async def admin_refund_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for admin refund integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret="whsec_pg_admin_refund_secret")
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_admin_manual_refund_concurrency_idempotency_and_recovery(
    admin_refund_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(admin_refund_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _ConcurrentPostgresRefundGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        confirm = await checkout_svc.confirm_checkout(
            user_id=ids["cust_user_id"],
            payload=CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=ids["slot_id"],
                address_id=ids["addr_id"],
            ),
            idempotency_key=f"checkout-refund-{uuid4()}",
        )
        order_id = confirm.order_id
        pi_id = confirm.payment_intent_id

        # Mark payment succeeded (exact captured 50.00 EUR for AC-06 verification)
        gw.intents[pi_id] = StripePaymentIntentSnapshot(
            payment_intent_id=pi_id,
            status="succeeded",
            amount_cents=to_stripe_cents(confirm.total_amount),
            currency="EUR",
            order_id_metadata=str(order_id),
        )
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyPaymentWebhookRepository(uow.session)
            await confirm_pending_order_payment(
                repo,
                order_id=order_id,
                payment_intent_id=pi_id,
                now=now,
                history_reason="PG admin refund payment confirmed",
                amount_captured_eur=confirm.total_amount,
            )
            await uow.commit()

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text(
                    "UPDATE payments SET amount_authorized = 50.00, amount_captured = 50.00 "
                    "WHERE order_id = :oid"
                ),
                {"oid": order_id},
            )
            await uow.commit()

        svc = AdminRefundService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )

        # 1. Issue €30.00 initial refund -> amount_refunded = 30.00
        first = await svc.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("30.00"), reason="Missing crate"),
            idempotency_key="mgr-refund-30",
            actor_user_id=ids["picker_user_id"],
            actor_role="STORE_MANAGER",
        )
        assert first.amount_refunded == Decimal("30.00")
        assert first.payment_status == PaymentStatus.PARTIALLY_REFUNDED

        # 2. AC-06 concurrent race: two simultaneous €15.00 manual refunds against €20.00 remaining
        gw.slow_delay_seconds = 0.08
        r1, r2 = await asyncio.gather(
            svc.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Concurrent A"),
                idempotency_key="mgr-race-1",
                actor_user_id=ids["picker_user_id"],
                actor_role="STORE_MANAGER",
            ),
            svc.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason="Concurrent B"),
                idempotency_key="mgr-race-2",
                actor_user_id=ids["picker_user_id"],
                actor_role="STORE_MANAGER",
            ),
            return_exceptions=True,
        )
        gw.slow_delay_seconds = 0.0

        successes = [r for r in (r1, r2) if not isinstance(r, BaseException)]
        failures = [r for r in (r1, r2) if isinstance(r, BaseException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert isinstance(failures[0], ValidationDomainError)
        assert failures[0].code == "REFUND_EXCEEDS_CAPTURED_AMOUNT"
        winner = successes[0]
        assert winner.amount_refunded == Decimal("45.00")
        assert winner.remaining_refundable_amount == Decimal("5.00")

        # Winning key idempotent replay returns cached result with no duplicate Stripe call
        calls_before_replay = len(gw.recorded_refund_keys)
        replay = await svc.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("15.00"), reason=winner.reason),
            idempotency_key=("mgr-race-1" if winner.reason == "Concurrent A" else "mgr-race-2"),
            actor_user_id=ids["picker_user_id"],
            actor_role="STORE_MANAGER",
        )
        assert replay.refund_id == winner.refund_id
        assert len(gw.recorded_refund_keys) == calls_before_replay

        # 3. Provider accepts refund BEFORE local DB finalization fails (network drop):
        #    503 releases lease; recover_stale_payments() reconciles the exact provider refund
        #    idempotently (zero duplicate Stripe refunds), enqueues ORDER_MANUAL_REFUND email, and
        #    retrying the same Idempotency-Key returns the finalized REFUNDED payment state.
        gw.fail_after_provider_accept_once = True
        with pytest.raises(ExternalServiceUnavailableError) as uncertain:
            await svc.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=None, reason="Final 5 EUR recovery"),
                idempotency_key="mgr-final-5",
                actor_user_id=ids["picker_user_id"],
                actor_role="ADMIN",
            )
        assert uncertain.value.code == "REFUND_STATUS_UNCERTAIN"
        keys_after_provider_accept = len(gw.recorded_refund_keys)

        lifecycle = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            webhook_secret=admin_refund_migrated_db.stripe_webhook_secret,
            now_fn=lambda: now + timedelta(minutes=2),
        )
        recovery_summary = await lifecycle.recover_stale_payments()
        assert recovery_summary.reconciled_pending_refunds == 1
        assert len(gw.recorded_refund_keys) == keys_after_provider_accept  # Reused idempotency key

        final_replay = await svc.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=None, reason="Final 5 EUR recovery"),
            idempotency_key="mgr-final-5",
            actor_user_id=ids["picker_user_id"],
            actor_role="ADMIN",
        )
        assert final_replay.status == RefundStatus.SUCCEEDED
        assert final_replay.payment_status == PaymentStatus.REFUNDED
        assert final_replay.amount_refunded == Decimal("50.00")
        assert final_replay.remaining_refundable_amount == Decimal("0.00")

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            pmt_row = (
                await uow.session.execute(
                    text(
                        "SELECT status, amount_captured, amount_refunded "
                        "FROM payments WHERE order_id = :oid"
                    ),
                    {"oid": order_id},
                )
            ).one()
            assert pmt_row.status == PaymentStatus.REFUNDED.value
            assert pmt_row.amount_captured == Decimal("50.00")
            assert pmt_row.amount_refunded == Decimal("50.00")

            req_audit_count = (
                await uow.session.execute(
                    text(
                        "SELECT COUNT(*) FROM audit_logs "
                        "WHERE entity_id = :oid AND action = 'ADMIN_MANUAL_REFUND_REQUESTED'"
                    ),
                    {"oid": order_id},
                )
            ).scalar_one()
            assert req_audit_count == 3

            succ_audit_count = (
                await uow.session.execute(
                    text(
                        "SELECT COUNT(*) FROM audit_logs "
                        "WHERE entity_id = :oid AND action = 'ADMIN_MANUAL_REFUND_SUCCEEDED'"
                    ),
                    {"oid": order_id},
                )
            ).scalar_one()
            assert succ_audit_count == 2

            outbox_count = (
                await uow.session.execute(
                    text(
                        "SELECT COUNT(*) FROM outbox_jobs "
                        "WHERE payload->>'event' = 'ORDER_MANUAL_REFUND' "
                        "AND payload->>'order_id' = :oid"
                    ),
                    {"oid": str(order_id)},
                )
            ).scalar_one()
            assert outbox_count == 3  # All 3 refunds (incl. recovery-finalized €5) notified cleanly
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_admin_manual_refund_pending_status_and_active_lease_guard(
    admin_refund_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory
    from app.core.exceptions import IdempotencyInProgressError

    engine = create_db_engine(admin_refund_migrated_db)
    session_factory = create_session_factory(engine)
    clock = {"now": datetime.now(UTC)}

    class _StatusControllingPgGateway(_PostgresOrdersGateway):
        def __init__(self) -> None:
            super().__init__()
            self.return_pending = False
            self.block_event: asyncio.Event | None = None
            self.entered_event: asyncio.Event | None = None

        async def create_refund(
            self,
            *,
            payment_intent_id: str,
            amount_cents: int,
            reason: str,
            idempotency_key: str,
        ) -> StripeRefundResult:
            if self.entered_event is not None:
                self.entered_event.set()
            if self.block_event is not None:
                await self.block_event.wait()
            if self.return_pending:
                self.refund_calls += 1
                refund_id = f"re_pending_{idempotency_key}"
                snap = StripeRefundSnapshot(
                    stripe_refund_id=refund_id,
                    payment_intent_id=payment_intent_id,
                    status="pending",
                    amount_cents=amount_cents,
                    currency="EUR",
                    idempotency_key_metadata=idempotency_key,
                )
                self.refunds[refund_id] = snap
                self.refunds_by_idempotency_key[idempotency_key] = snap
                return StripeRefundResult(
                    stripe_refund_id=refund_id,
                    status="pending",
                    amount_cents=amount_cents,
                )
            return await super().create_refund(
                payment_intent_id=payment_intent_id,
                amount_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key,
            )

        async def retrieve_refund(
            self,
            *,
            refund_id: str,
        ) -> StripeRefundSnapshot | None:
            snap = await super().retrieve_refund(refund_id=refund_id)
            if snap is not None and refund_id.startswith("re_pending_"):
                return StripeRefundSnapshot(
                    stripe_refund_id=snap.stripe_refund_id,
                    payment_intent_id=snap.payment_intent_id,
                    status="pending" if self.return_pending else "succeeded",
                    amount_cents=snap.amount_cents,
                    currency=snap.currency,
                    idempotency_key_metadata=snap.idempotency_key_metadata,
                )
            return snap

    gw = _StatusControllingPgGateway()
    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, clock["now"])
            await uow.commit()

        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: clock["now"],
        )
        confirm = await checkout_svc.confirm_checkout(
            user_id=ids["cust_user_id"],
            payload=CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=ids["slot_id"],
                address_id=ids["addr_id"],
            ),
            idempotency_key=f"checkout-pend-{uuid4()}",
        )
        order_id = confirm.order_id
        pi_id = confirm.payment_intent_id
        gw.intents[pi_id] = StripePaymentIntentSnapshot(
            payment_intent_id=pi_id,
            status="succeeded",
            amount_cents=to_stripe_cents(confirm.total_amount),
            currency="EUR",
            order_id_metadata=str(order_id),
        )
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyPaymentWebhookRepository(uow.session)
            await confirm_pending_order_payment(
                repo,
                order_id=order_id,
                payment_intent_id=pi_id,
                now=clock["now"],
                history_reason="PG payment confirmed",
                amount_captured_eur=confirm.total_amount,
            )
            await uow.commit()

        svc = AdminRefundService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: clock["now"],
        )

        # 1. Stripe status="pending" preserves PENDING in PostgreSQL and is later reconciled
        gw.return_pending = True
        pend_resp = await svc.issue_manual_refund(
            order_id=order_id,
            payload=AdminManualRefundRequest(amount=Decimal("5.00"), reason="Pending pg"),
            idempotency_key="pg-pending-k1",
            actor_user_id=ids["picker_user_id"],
            actor_role="STORE_MANAGER",
        )
        assert pend_resp.status == RefundStatus.PENDING
        assert pend_resp.amount_refunded == Decimal("0.00")

        lifecycle = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            webhook_secret=admin_refund_migrated_db.stripe_webhook_secret,
            now_fn=lambda: clock["now"] + timedelta(minutes=2),
        )
        # While Stripe is still pending, recovery preserves PENDING (0 reconciled)
        res_still_pending = await lifecycle.recover_stale_payments()
        assert res_still_pending.reconciled_pending_refunds == 0

        # Once Stripe flips to succeeded, recovery reconciles PENDING -> SUCCEEDED
        gw.return_pending = False
        res_settled = await lifecycle.recover_stale_payments()
        assert res_settled.reconciled_pending_refunds == 1

        # 2. Active 120s lease is NOT bypassed by retry at +45s
        gw.entered_event = asyncio.Event()
        gw.block_event = asyncio.Event()
        in_flight = asyncio.create_task(
            svc.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=Decimal("2.00"), reason="Slow pg"),
                idempotency_key="pg-lease-k2",
                actor_user_id=ids["picker_user_id"],
                actor_role="STORE_MANAGER",
            )
        )
        await gw.entered_event.wait()

        clock["now"] = clock["now"] + timedelta(seconds=45)
        with pytest.raises(IdempotencyInProgressError):
            await svc.issue_manual_refund(
                order_id=order_id,
                payload=AdminManualRefundRequest(amount=Decimal("2.00"), reason="Slow pg"),
                idempotency_key="pg-lease-k2",
                actor_user_id=ids["picker_user_id"],
                actor_role="STORE_MANAGER",
            )

        gw.block_event.set()
        done_resp = await in_flight
        assert done_resp.status == RefundStatus.SUCCEEDED
        assert done_resp.amount_refunded == Decimal("7.00")
    finally:
        await engine.dispose()
