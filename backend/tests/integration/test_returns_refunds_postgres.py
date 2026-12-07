import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ValidationDomainError
from app.core.money import to_stripe_cents
from app.core.security import UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import StripePaymentIntentSnapshot
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.inventory.models import InventoryMovementReason
from app.modules.orders.models import OrderStatus
from app.modules.payments.models import PaymentStatus, RefundStatus
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from app.modules.payments.service import PaymentLifecycleService
from app.modules.payments.transitions import confirm_pending_order_payment
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestStatus,
    ReturnMethod,
    ReturnStatus,
)
from app.modules.returns_refunds.schemas import (
    RefundRequestApproveRequest,
    RefundRequestCreateRequest,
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
from app.modules.slots.models import FulfilmentType
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.test_admin_refunds_postgres import _ConcurrentPostgresRefundGateway
from tests.integration.test_orders_postgres import _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


@pytest.fixture
async def returns_refunds_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for 3G.7 integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret="whsec_pg_returns_refunds_secret")
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_returns_refunds_concurrency_inspection_and_stripe_recovery(
    returns_refunds_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(returns_refunds_migrated_db)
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
            idempotency_key=f"pg-3g7-checkout-{uuid4()}",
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
                now=now,
                history_reason="PG 3G.7 payment confirmed",
                amount_captured_eur=confirm.total_amount,
            )
            await uow.commit()

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text("UPDATE orders SET status = :st WHERE id = :oid"),
                {"st": OrderStatus.DELIVERED.value, "oid": order_id},
            )
            await uow.session.execute(
                text(
                    "UPDATE payments SET amount_authorized = 40.00, amount_captured = 40.00 "
                    "WHERE order_id = :oid"
                ),
                {"oid": order_id},
            )
            order_items = (
                await uow.session.execute(
                    text(
                        "SELECT id, product_id, ordered_qty FROM order_items "
                        "WHERE order_id = :oid ORDER BY sku_snapshot"
                    ),
                    {"oid": order_id},
                )
            ).all()
            await uow.commit()

        target_item_id = order_items[0].id
        target_prod_id = order_items[0].product_id

        svc = ReturnsRefundsService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )

        # 1. Create physical return; restock occurs only for restockable_qty on INSPECTED
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            inv_before = (
                await uow.session.execute(
                    text("SELECT on_hand_qty FROM inventory_items WHERE product_id = :pid"),
                    {"pid": target_prod_id},
                )
            ).scalar_one()

        ret = await svc.create_customer_return(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=ReturnCreateRequest(
                return_method=ReturnMethod.IN_STORE_DROP_OFF,
                reason="Damaged box & unopened spare",
                items=[
                    ReturnItemCreateInput(order_item_id=target_item_id, requested_qty=Decimal("2"))
                ],
            ),
        )
        await svc.authorize_return(
            return_id=ret.id,
            payload=ReturnDecisionRequest(note="Drop off at desk"),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )
        await svc.receive_return(
            return_id=ret.id,
            payload=ReturnReceiveRequest(
                items=[
                    ReturnReceiveItemInput(
                        return_item_id=ret.items[0].id, received_qty=Decimal("2")
                    )
                ]
            ),
            idempotency_key="pg-ret-rec-1",
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )
        inspected = await svc.inspect_return(
            return_id=ret.id,
            payload=ReturnInspectRequest(
                items=[
                    ReturnInspectItemInput(
                        return_item_id=ret.items[0].id,
                        restockable_qty=Decimal("1"),
                        damaged_qty=Decimal("1"),
                        disposed_qty=Decimal("0"),
                        inspection_note="1 intact, 1 dented",
                    )
                ]
            ),
            idempotency_key="pg-ret-insp-1",
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )
        assert inspected.status == ReturnStatus.INSPECTED

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            inv_after = (
                await uow.session.execute(
                    text("SELECT on_hand_qty FROM inventory_items WHERE product_id = :pid"),
                    {"pid": target_prod_id},
                )
            ).scalar_one()
            assert inv_after == inv_before + Decimal("1.000")
            mv = (
                await uow.session.execute(
                    text(
                        "SELECT reason, delta_qty, reference_id FROM inventory_movements "
                        "WHERE reference_id = :rid"
                    ),
                    {"rid": ret.id},
                )
            ).one()
            assert mv.reason == InventoryMovementReason.RETURN_RESTOCK.value
            assert mv.delta_qty == Decimal("1.000")

        # 2. Concurrent refund request approvals competing for €40.00 captured (€25 + €25)
        rr1 = await svc.create_customer_refund_request(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
                reason="Claim 1",
                requested_amount=Decimal("25.00"),
            ),
        )
        rr2 = await svc.create_customer_refund_request(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.QUALITY_ISSUE,
                reason="Claim 2",
                requested_amount=Decimal("25.00"),
            ),
        )
        gw.slow_delay_seconds = 0.08
        r1, r2 = await asyncio.gather(
            svc.approve_refund_request(
                request_id=rr1.id,
                payload=RefundRequestApproveRequest(),
                idempotency_key="pg-race-rr1",
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.STORE_MANAGER.value,
            ),
            svc.approve_refund_request(
                request_id=rr2.id,
                payload=RefundRequestApproveRequest(),
                idempotency_key="pg-race-rr2",
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.STORE_MANAGER.value,
            ),
            return_exceptions=True,
        )
        gw.slow_delay_seconds = 0.0
        wins = [r for r in (r1, r2) if not isinstance(r, BaseException)]
        losses = [r for r in (r1, r2) if isinstance(r, BaseException)]
        assert len(wins) == 1
        assert len(losses) == 1
        assert isinstance(losses[0], ValidationDomainError)
        assert losses[0].code == "REFUND_EXCEEDS_CAPTURED_AMOUNT"

        # 3. Uncertain Stripe timeout -> PaymentLifecycleService reconciles -> REFUNDED
        rr3 = await svc.create_customer_refund_request(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.OTHER,
                reason="Final 15 EUR uncertain recovery",
                requested_amount=Decimal("15.00"),
            ),
        )
        gw.fail_after_provider_accept_once = True
        with pytest.raises(Exception) as exc_info:
            await svc.approve_refund_request(
                request_id=rr3.id,
                payload=RefundRequestApproveRequest(),
                idempotency_key="pg-rr3-uncertain",
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.ADMIN.value,
            )
        assert getattr(exc_info.value, "code", None) == "REFUND_STATUS_UNCERTAIN"
        keys_before_rec = len(gw.recorded_refund_keys)

        lifecycle = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            webhook_secret=returns_refunds_migrated_db.stripe_webhook_secret,
            now_fn=lambda: now + timedelta(minutes=3),
        )
        summary = await lifecycle.recover_stale_payments()
        assert summary.reconciled_pending_refunds == 1
        assert len(gw.recorded_refund_keys) == keys_before_rec

        synced_rr3 = await svc.get_admin_refund_request_detail(rr3.id)
        assert synced_rr3.status == RefundRequestStatus.REFUNDED
        assert synced_rr3.refund is not None
        assert synced_rr3.refund.status == RefundStatus.SUCCEEDED

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            pmt_row = (
                await uow.session.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": order_id},
                )
            ).one()
            assert pmt_row.status == PaymentStatus.REFUNDED.value
            assert pmt_row.amount_refunded == Decimal("40.00")
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_return_inspection_db_triggers_and_item_refund_cap(
    returns_refunds_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(returns_refunds_migrated_db)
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
            idempotency_key=f"pg-3g7-trig-checkout-{uuid4()}",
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
                now=now,
                history_reason="PG trigger test payment confirmed",
                amount_captured_eur=confirm.total_amount,
            )
            await uow.commit()

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text("UPDATE orders SET status = :st WHERE id = :oid"),
                {"st": OrderStatus.DELIVERED.value, "oid": order_id},
            )
            await uow.session.execute(
                text(
                    "UPDATE payments SET amount_authorized = 50.00, amount_captured = 50.00 "
                    "WHERE order_id = :oid"
                ),
                {"oid": order_id},
            )
            order_item_row = (
                await uow.session.execute(
                    text(
                        "SELECT id, line_total FROM order_items "
                        "WHERE order_id = :oid ORDER BY sku_snapshot LIMIT 1"
                    ),
                    {"oid": order_id},
                )
            ).one()
            await uow.commit()

        item_id = order_item_row.id
        line_total = Decimal(order_item_row.line_total)
        first_claim = (line_total / Decimal("2")).quantize(Decimal("0.01"))
        second_over_claim = line_total - first_claim + Decimal("0.50")

        svc = ReturnsRefundsService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )

        # 1. Cumulative per-item refund cap holds in PostgreSQL across REQUESTED, UNDER_REVIEW,
        #    concurrent creates, and concurrent approvals even when payment cap is 50.00 EUR.
        req_first = await svc.create_customer_refund_request(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=RefundRequestCreateRequest(
                reason_code=RefundReasonCode.DAMAGED_OR_SPOILED,
                reason="First partial line claim",
                items=[
                    RefundRequestItemInput(
                        order_item_id=item_id,
                        requested_qty=Decimal("1"),
                        requested_amount=first_claim,
                    )
                ],
            ),
        )
        await svc.review_refund_request(
            request_id=req_first.id,
            payload=RefundRequestReviewRequest(resolution_note="Reviewing first line claim"),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )
        with pytest.raises(ValidationDomainError) as item_cap_exc:
            await svc.create_customer_refund_request(
                user_id=ids["cust_user_id"],
                order_id=order_id,
                payload=RefundRequestCreateRequest(
                    reason_code=RefundReasonCode.QUALITY_ISSUE,
                    reason="Second over-claiming UNDER_REVIEW line",
                    items=[
                        RefundRequestItemInput(
                            order_item_id=item_id,
                            requested_qty=Decimal("1"),
                            requested_amount=second_over_claim,
                        )
                    ],
                ),
            )
        assert item_cap_exc.value.code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

        remaining_for_item = (line_total - first_claim).quantize(Decimal("0.01"))
        c1, c2 = await asyncio.gather(
            svc.create_customer_refund_request(
                user_id=ids["cust_user_id"],
                order_id=order_id,
                payload=RefundRequestCreateRequest(
                    reason_code=RefundReasonCode.QUALITY_ISSUE,
                    reason="Concurrent remaining item claim 1",
                    items=[
                        RefundRequestItemInput(
                            order_item_id=item_id,
                            requested_qty=Decimal("1"),
                            requested_amount=remaining_for_item,
                        )
                    ],
                ),
            ),
            svc.create_customer_refund_request(
                user_id=ids["cust_user_id"],
                order_id=order_id,
                payload=RefundRequestCreateRequest(
                    reason_code=RefundReasonCode.QUALITY_ISSUE,
                    reason="Concurrent remaining item claim 2",
                    items=[
                        RefundRequestItemInput(
                            order_item_id=item_id,
                            requested_qty=Decimal("1"),
                            requested_amount=remaining_for_item,
                        )
                    ],
                ),
            ),
            return_exceptions=True,
        )
        create_wins = [r for r in (c1, c2) if not isinstance(r, BaseException)]
        create_losses = [r for r in (c1, c2) if isinstance(r, BaseException)]
        assert len(create_wins) == 1
        assert len(create_losses) == 1
        assert isinstance(create_losses[0], ValidationDomainError)
        assert create_losses[0].code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

        req_second = create_wins[0]
        assert not isinstance(req_second, BaseException)
        gw.slow_delay_seconds = 0.08
        app1, app2 = await asyncio.gather(
            svc.approve_refund_request(
                request_id=req_first.id,
                payload=RefundRequestApproveRequest(approved_amount=first_claim + Decimal("1.00")),
                idempotency_key="pg-item-conc-app-1",
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.STORE_MANAGER.value,
            ),
            svc.approve_refund_request(
                request_id=req_second.id,
                payload=RefundRequestApproveRequest(),
                idempotency_key="pg-item-conc-app-2",
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.STORE_MANAGER.value,
            ),
            return_exceptions=True,
        )
        gw.slow_delay_seconds = 0.0
        app_wins = [r for r in (app1, app2) if not isinstance(r, BaseException)]
        app_losses = [r for r in (app1, app2) if isinstance(r, BaseException)]
        assert len(app_wins) == 1
        assert len(app_losses) == 1
        assert isinstance(app_losses[0], ValidationDomainError)
        assert app_losses[0].code == "EXCEEDS_ITEM_REFUNDABLE_CAP"

        # 2. DB constraint triggers reject marking return INSPECTED without exact qty conservation,
        #    and reject non-zero inspection dispositions while return status is non-INSPECTED.
        ret = await svc.create_customer_return(
            user_id=ids["cust_user_id"],
            order_id=order_id,
            payload=ReturnCreateRequest(
                return_method=ReturnMethod.IN_STORE_DROP_OFF,
                reason="Trigger test return",
                items=[ReturnItemCreateInput(order_item_id=item_id, requested_qty=Decimal("2"))],
            ),
        )
        await svc.receive_return(
            return_id=ret.id,
            payload=ReturnReceiveRequest(
                items=[
                    ReturnReceiveItemInput(
                        return_item_id=ret.items[0].id, received_qty=Decimal("2")
                    )
                ]
            ),
            idempotency_key="pg-trig-rec-1",
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )

        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(
                    text("UPDATE return_items SET restockable_qty = 1.000 WHERE return_id = :rid"),
                    {"rid": ret.id},
                )
                await uow.session.execute(
                    text("UPDATE return_requests SET status = 'INSPECTED' WHERE id = :rid"),
                    {"rid": ret.id},
                )
                await uow.commit()

        with pytest.raises(IntegrityError):
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(
                    text("UPDATE return_items SET restockable_qty = 2.000 WHERE return_id = :rid"),
                    {"rid": ret.id},
                )
                await uow.commit()
    finally:
        await engine.dispose()
