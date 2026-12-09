import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ConflictError, ExternalServiceUnavailableError
from app.core.money import to_stripe_cents
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import (
    StripePaymentIntentSnapshot,
    StripeRefundSnapshot,
)
from app.modules.notifications.schemas import OutboxJobStatus, OutboxJobType
from app.modules.notifications.service import OutboxProcessorService
from app.modules.orders.models import OrderModel
from app.modules.payments.models import (
    PaymentStatus,
    ReconciliationRunStatus,
    RefundStatus,
)
from app.modules.payments.reconciliation_service import StripeReconciliationService
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from sqlalchemy import text

from tests.integration.test_orders_postgres import (
    _checkout_and_confirm,
    _PostgresOrdersGateway,
    _seed_postgres_world,
)
from tests.integration.test_payments_postgres import _run_alembic

_WEBHOOK_SECRET = "whsec_pg_reconciliation_secret_1234"


@pytest.fixture
async def reconcile_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for reconciliation integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret=_WEBHOOK_SECRET)
    finally:
        _run_alembic("downgrade", "base")


class _PostgresReconcileGateway(_PostgresOrdersGateway):
    def __init__(self) -> None:
        super().__init__()
        self.list_pis: list[StripePaymentIntentSnapshot] = []
        self.list_refunds_items: list[StripeRefundSnapshot] = []
        self.fail_list = False
        self.list_calls = 0
        self.list_gate_entered: asyncio.Event | None = None
        self.list_gate_release: asyncio.Event | None = None

    async def list_payment_intents(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripePaymentIntentSnapshot]:
        _ = (created_gte, created_lt)
        self.list_calls += 1
        if self.list_gate_entered is not None and self.list_gate_release is not None:
            self.list_gate_entered.set()
            await self.list_gate_release.wait()
        if self.fail_list:
            raise ExternalServiceUnavailableError(
                "Stripe list timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return [
            pi
            for pi in self.list_pis
            if pi.created_at is None or (created_gte <= pi.created_at < created_lt)
        ]

    async def list_refunds(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripeRefundSnapshot]:
        _ = (created_gte, created_lt)
        if self.fail_list:
            raise ExternalServiceUnavailableError(
                "Stripe refunds timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return [
            rf
            for rf in self.list_refunds_items
            if rf.created_at is None or (created_gte <= rf.created_at < created_lt)
        ]


class _RecordingEmailDispatcher:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        self.sent.append(
            {
                "to_email": to_email,
                "subject": subject,
                "body_text": body_text,
                "body_html": body_html,
            }
        )


class _RecordingPushDispatcher:
    async def send_push(
        self,
        *,
        tokens: Any,
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        _ = (tokens, title, body, data)
        return []


@pytest.mark.integration
async def test_postgres_reconciliation_concurrency_safe_pending_and_outbox_recovery(
    reconcile_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(reconcile_migrated_db)
    session_factory = create_session_factory(engine)
    gw = _PostgresReconcileGateway()

    period_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    period_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    tx_now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock = [datetime(2026, 12, 4, 0, 15, tzinfo=UTC)]

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, tx_now)
            await uow.commit()

        order_id = await _checkout_and_confirm(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=tx_now,
            idem_key="pg-reconcile-k1",
            promo_code="PGPROMO",
        )

        ref_settled_id = uuid4()
        ref_pending_expired_id = uuid4()

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            pmt_row = (
                await uow.session.execute(
                    text(
                        "SELECT id, stripe_payment_intent_id, amount_captured "
                        "FROM payments WHERE order_id = :oid"
                    ),
                    {"oid": order_id},
                )
            ).one()
            payment_id: UUID = pmt_row[0]
            pi_id: str = str(pmt_row[1])
            amount_captured: Decimal = pmt_row[2]

            await uow.session.execute(
                text(
                    "INSERT INTO refunds "
                    "(id, payment_id, order_id, stripe_refund_id, amount, reason, status, "
                    "locked_by, lease_expires_at, created_at) "
                    "VALUES "
                    "(:r1, :pid, :oid, 're_settled_pg', 5.00, 'Partial item missing', 'SUCCEEDED', "
                    "NULL, NULL, :c1), "
                    "(:r2, :pid, :oid, NULL, 4.00, 'Crash after Stripe create', 'PENDING', "
                    "'dead-worker', :exp, :c2)"
                ),
                {
                    "r1": ref_settled_id,
                    "r2": ref_pending_expired_id,
                    "pid": payment_id,
                    "oid": order_id,
                    "c1": tx_now + timedelta(minutes=10),
                    "exp": tx_now + timedelta(minutes=20),
                    "c2": tx_now + timedelta(minutes=15),
                },
            )
            await uow.session.execute(
                text("UPDATE payments SET amount_refunded = 5.00, status = :st WHERE id = :pid"),
                {"st": PaymentStatus.PARTIALLY_REFUNDED.value, "pid": payment_id},
            )
            await uow.commit()

        gw.list_pis.append(
            StripePaymentIntentSnapshot(
                payment_intent_id=pi_id,
                status="succeeded",
                amount_cents=to_stripe_cents(amount_captured),
                currency="EUR",
                order_id_metadata=str(order_id),
                created_at=tx_now,
            )
        )
        gw.list_refunds_items.extend(
            [
                StripeRefundSnapshot(
                    stripe_refund_id="re_settled_pg",
                    payment_intent_id=pi_id,
                    status="succeeded",
                    amount_cents=500,
                    currency="EUR",
                    created_at=tx_now + timedelta(minutes=10),
                ),
                StripeRefundSnapshot(
                    stripe_refund_id="re_safe_pg",
                    payment_intent_id=pi_id,
                    status="succeeded",
                    amount_cents=400,
                    currency="EUR",
                    created_at=tx_now + timedelta(minutes=15),
                    idempotency_key_metadata=f"refund_{ref_pending_expired_id}",
                ),
                StripeRefundSnapshot(
                    stripe_refund_id="re_orphan_pg",
                    payment_intent_id=pi_id,
                    status="succeeded",
                    amount_cents=200,
                    currency="EUR",
                    created_at=tx_now + timedelta(minutes=30),
                ),
            ]
        )

        gw.list_gate_entered = asyncio.Event()
        gw.list_gate_release = asyncio.Event()

        svc = StripeReconciliationService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            alert_email="finance@store.ie",
            lease_ttl=timedelta(minutes=5),
            now_fn=lambda: clock[0],
        )

        # Simultaneous calls: first holds RUNNING lease while second is rejected without Stripe call
        task_a = asyncio.create_task(
            svc.reconcile_window(period_start=period_start, period_end=period_end)
        )
        await gw.list_gate_entered.wait()
        with pytest.raises(ConflictError) as conc_exc:
            await svc.reconcile_window(period_start=period_start, period_end=period_end)
        assert conc_exc.value.code == "RECONCILIATION_IN_PROGRESS"
        assert gw.list_calls == 1

        gw.list_gate_release.set()
        gw.list_gate_entered = None
        gw.list_gate_release = None
        run_a = await task_a
        assert gw.list_calls == 1
        assert run_a.status == ReconciliationRunStatus.MISMATCH_FOUND
        assert run_a.discrepancy_count == 1
        assert run_a.discrepancies[0]["type"] == "MISSING_LOCAL_REFUND"
        assert run_a.discrepancies[0]["stripe_refund_id"] == "re_orphan_pg"

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            run_count = await uow.session.scalar(text("SELECT count(*) FROM reconciliation_runs"))
            assert run_count == 1

            refund_rows = (
                await uow.session.execute(
                    text(
                        "SELECT id, status, stripe_refund_id, locked_by, lease_expires_at "
                        "FROM refunds WHERE order_id = :oid"
                    ),
                    {"oid": order_id},
                )
            ).all()
            assert len(refund_rows) == 2
            refund_by_id = {row[0]: row for row in refund_rows}
            safe_row = refund_by_id[ref_pending_expired_id]
            assert safe_row[1] == RefundStatus.SUCCEEDED.value
            assert safe_row[2] == "re_safe_pg"
            assert safe_row[3] is None
            assert safe_row[4] is None

            pmt_refunded = await uow.session.scalar(
                text("SELECT amount_refunded FROM payments WHERE id = :pid"),
                {"pid": payment_id},
            )
            assert pmt_refunded == Decimal("9.00")

            audit_actions = set(
                (
                    await uow.session.scalars(
                        text(
                            "SELECT action FROM audit_logs WHERE action IN ("
                            "'RECONCILE_SAFE_PENDING_REFUND_FINALIZED', "
                            "'STRIPE_RECONCILIATION_MISMATCH')"
                        )
                    )
                ).all()
            )
            assert audit_actions == {
                "RECONCILE_SAFE_PENDING_REFUND_FINALIZED",
                "STRIPE_RECONCILIATION_MISMATCH",
            }

            mismatch_email_count = await uow.session.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"reconcile_mismatch:{run_a.id}"},
            )
            assert mismatch_email_count == 1

        # Outbox scheduling + interrupted Stripe failure + automatic recovery on retry
        day2_now = datetime(2026, 12, 5, 0, 5, tzinfo=UTC)
        clock[0] = day2_now
        outbox_clock = [day2_now]
        email_dispatcher = _RecordingEmailDispatcher()
        processor = OutboxProcessorService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            email_dispatcher=email_dispatcher,
            push_dispatcher=_RecordingPushDispatcher(),
            outbox_encryption_key="test-key-32-bytes-minimum-123456",
            stripe_reconciliation_fn=svc.reconcile_from_outbox_payload,
            now_fn=lambda: outbox_clock[0],
            jitter_fn=lambda _limit: 0.0,
        )

        assert await processor.schedule_daily_stripe_reconciliation() is True
        assert await processor.schedule_daily_stripe_reconciliation() is False

        # First process sends outbox emails (order confirm, reconciled refund, mismatch alert)
        # and retries the day2 reconciliation job.
        gw.fail_list = True
        tick1 = await processor.process_next_batch(worker_id="pg-rec-worker")
        assert tick1.sent == 3
        assert tick1.retried == 1
        finance_alerts = [
            mail for mail in email_dispatcher.sent if mail["to_email"] == "finance@store.ie"
        ]
        assert len(finance_alerts) == 1
        customer_emails = [
            mail for mail in email_dispatcher.sent if mail["to_email"] != "finance@store.ie"
        ]
        assert len(customer_emails) == 2
        assert any("confirmed" in mail["subject"].lower() for mail in customer_emails)
        assert any(
            mail["subject"].startswith("Refund processed for order ") for mail in customer_emails
        )

        day2_start = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
        day2_end = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            failed_row = (
                await uow.session.execute(
                    text(
                        "SELECT status, error_message FROM reconciliation_runs "
                        "WHERE period_start = :ps AND period_end = :pe"
                    ),
                    {"ps": day2_start, "pe": day2_end},
                )
            ).one()
            assert failed_row[0] == ReconciliationRunStatus.FAILED.value
            assert "Stripe list timeout" in str(failed_row[1])

        # Recover Stripe availability and advance past backoff
        gw.fail_list = False
        outbox_clock[0] = day2_now + timedelta(minutes=2)
        clock[0] = outbox_clock[0]
        tick2 = await processor.process_next_batch(worker_id="pg-rec-worker")
        assert tick2.sent == 1
        assert tick2.retried == 0

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            job_status = await uow.session.scalar(
                text("SELECT status FROM outbox_jobs WHERE job_type = :jt"),
                {"jt": OutboxJobType.RECONCILE_STRIPE.value},
            )
            assert job_status == OutboxJobStatus.SENT.value

        listed = await svc.list_runs(limit=10, offset=0)
        assert listed.total == 2
        assert listed.items[0].period_start == day2_start
        assert listed.items[0].status == ReconciliationRunStatus.MATCHED
        assert listed.items[0].error_message is None
        assert listed.items[1].id == run_a.id
        assert listed.items[1].status == ReconciliationRunStatus.MISMATCH_FOUND

        # Simulate crashed worker leaving a stale RUNNING lease on day2 and verify recovery
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text(
                    "UPDATE reconciliation_runs "
                    "SET status = 'RUNNING', locked_by = 'crashed-pg-pod', "
                    "lease_expires_at = :exp, completed_at = NULL "
                    "WHERE period_start = :ps AND period_end = :pe"
                ),
                {
                    "exp": clock[0] - timedelta(seconds=10),
                    "ps": day2_start,
                    "pe": day2_end,
                },
            )
            await uow.commit()

        recovered_day2 = await svc.reconcile_window(period_start=day2_start, period_end=day2_end)
        assert recovered_day2.status == ReconciliationRunStatus.MATCHED
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            lease_cols = (
                await uow.session.execute(
                    text(
                        "SELECT locked_by, lease_expires_at FROM reconciliation_runs "
                        "WHERE id = :rid"
                    ),
                    {"rid": recovered_day2.id},
                )
            ).one()
            assert lease_cols[0] is None
            assert lease_cols[1] is None
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_reconciliation_aborts_safe_refund_resolution_if_lease_acquired_before_lock(
    reconcile_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(reconcile_migrated_db)
    session_factory = create_session_factory(engine)
    gw = _PostgresReconcileGateway()

    period_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    period_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    tx_now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    run_time = datetime(2026, 12, 4, 0, 30, tzinfo=UTC)

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, tx_now)
            await uow.commit()

        order_id = await _checkout_and_confirm(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=tx_now,
            idem_key="pg-lease-race-k1",
            promo_code="PGPROMO",
        )

        pending_ref_id = uuid4()
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            pmt_row = (
                await uow.session.execute(
                    text(
                        "SELECT id, stripe_payment_intent_id, amount_captured "
                        "FROM payments WHERE order_id = :oid"
                    ),
                    {"oid": order_id},
                )
            ).one()
            payment_id: UUID = pmt_row[0]
            pi_id = str(pmt_row[1])
            amount_captured: Decimal = pmt_row[2]

            await uow.session.execute(
                text(
                    "INSERT INTO refunds "
                    "(id, payment_id, order_id, stripe_refund_id, amount, reason, status, "
                    "locked_by, lease_expires_at, created_at) "
                    "VALUES (:rid, :pid, :oid, NULL, 10.00, 'Race condition test', 'PENDING', "
                    "'crashed-worker', :exp, :created_at)"
                ),
                {
                    "rid": pending_ref_id,
                    "pid": payment_id,
                    "oid": order_id,
                    "exp": tx_now + timedelta(minutes=10),
                    "created_at": tx_now + timedelta(minutes=5),
                },
            )
            await uow.commit()

        gw.list_pis.append(
            StripePaymentIntentSnapshot(
                payment_intent_id=pi_id,
                status="succeeded",
                amount_cents=to_stripe_cents(amount_captured),
                currency="EUR",
                order_id_metadata=str(order_id),
                created_at=tx_now,
            )
        )
        gw.list_refunds_items.append(
            StripeRefundSnapshot(
                stripe_refund_id="re_race_pg",
                payment_intent_id=pi_id,
                status="succeeded",
                amount_cents=1000,
                currency="EUR",
                created_at=tx_now + timedelta(minutes=5),
                idempotency_key_metadata=f"refund_{pending_ref_id}",
            )
        )

        race_triggered = False

        class _RacingReconcileRepo(SqlAlchemyPaymentWebhookRepository):
            async def get_order_by_id(
                self, target_order_id: UUID, *, for_update: bool = False
            ) -> OrderModel | None:
                nonlocal race_triggered
                if for_update and target_order_id == order_id and not race_triggered:
                    race_triggered = True
                    # Concurrent refund worker claims the expired lease right before row locks
                    async with SqlAlchemyUnitOfWork(session_factory) as worker_uow:
                        worker_repo = SqlAlchemyPaymentWebhookRepository(worker_uow.session)
                        claimed = await worker_repo.claim_pending_refund_candidates(
                            stale_before=run_time,
                            now=run_time,
                            lease_owner="live-pg-worker",
                            lease_expires_at=run_time + timedelta(minutes=2),
                            limit=10,
                        )
                        assert len(claimed) == 1
                        await worker_uow.commit()
                return await super().get_order_by_id(target_order_id, for_update=for_update)

        svc = StripeReconciliationService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            repo_factory=lambda session: _RacingReconcileRepo(session),
            now_fn=lambda: run_time,
        )

        run = await svc.reconcile_window(period_start=period_start, period_end=period_end)
        assert race_triggered is True
        assert run.status == ReconciliationRunStatus.MISMATCH_FOUND
        assert run.summary["auto_resolved_count"] == 0
        assert run.summary["auto_resolved_refund_ids"] == []
        assert any(d["type"] == "REFUND_PENDING_ACTIVE_LEASE" for d in run.discrepancies)

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ref_state = (
                await uow.session.execute(
                    text(
                        "SELECT status, stripe_refund_id, locked_by, lease_expires_at "
                        "FROM refunds WHERE id = :rid"
                    ),
                    {"rid": pending_ref_id},
                )
            ).one()
            assert ref_state[0] == RefundStatus.PENDING.value
            assert ref_state[1] is None
            assert ref_state[2] == "live-pg-worker"
            assert ref_state[3] > run_time

            pmt_refunded = await uow.session.scalar(
                text("SELECT amount_refunded FROM payments WHERE id = :pid"),
                {"pid": payment_id},
            )
            assert pmt_refunded == Decimal("0.00")
    finally:
        await engine.dispose()
