import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    InvalidOrderStateTransitionError,
)
from app.core.money import to_stripe_cents
from app.core.security import PasswordHasher, UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import StripePaymentIntentSnapshot, StripeRefundResult
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.orders.models import OrderStatus, StockReservationStatus
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    CustomerOrderCancelRequest,
    OrderItemPickAction,
    OrderItemPickRequest,
    OrderItemSubstituteRequest,
)
from app.modules.orders.service import OrdersService
from app.modules.payments.models import PaymentStatus, RefundStatus
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from app.modules.payments.service import PaymentLifecycleService
from app.modules.payments.transitions import confirm_pending_order_payment
from app.modules.slots.models import FulfilmentType
from sqlalchemy import text

from tests.integration.test_payments_postgres import _PostgresStripeGateway, _run_alembic

_WEBHOOK_SECRET = "whsec_pg_orders_secret_1234"


@pytest.fixture
async def orders_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for orders integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret=_WEBHOOK_SECRET)
    finally:
        _run_alembic("downgrade", "base")


class _PostgresOrdersGateway(_PostgresStripeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.fail_refund_transient = False

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        if self.fail_refund_transient:
            raise ExternalServiceUnavailableError("Stripe 503 during refund")
        return await super().create_refund(
            payment_intent_id=payment_intent_id,
            amount_cents=amount_cents,
            reason=reason,
            idempotency_key=idempotency_key,
        )


async def _seed_postgres_world(session: Any, now: datetime) -> dict[str, UUID]:
    hasher = PasswordHasher()
    cust_user_id = uuid4()
    picker_user_id = uuid4()
    profile_id = uuid4()
    addr_id = uuid4()
    cat_id = uuid4()
    tax_id = uuid4()
    prod_a_id = uuid4()
    prod_b_id = uuid4()
    prod_sub_id = uuid4()
    slot_id = uuid4()
    cart_id = uuid4()
    promo_id = uuid4()

    await session.execute(
        text(
            "INSERT INTO users (id, email, password_hash, role, is_active) VALUES "
            "(:cu, 'cust.pg@example.ie', :pw, 'CUSTOMER', TRUE), "
            "(:pu, 'picker.pg@store.ie', :pw, 'PICKER_STAFF', TRUE)"
        ),
        {"cu": cust_user_id, "pu": picker_user_id, "pw": hasher.hash_password("Pass1234!")},
    )
    await session.execute(
        text(
            "INSERT INTO customer_profiles "
            "(id, user_id, first_name, last_name, phone, default_substitution_pref) VALUES "
            "(:pid, :uid, 'Aoife', 'Murphy', '+353871112233', 'ALLOW_SIMILAR')"
        ),
        {"pid": profile_id, "uid": cust_user_id},
    )
    await session.execute(
        text(
            "INSERT INTO customer_addresses "
            "(id, customer_id, label, line_1, city, county, eircode, is_default) VALUES "
            "(:aid, :cid, 'Home', '12 Baggot St', 'Dublin', 'Dublin', 'D02XY12', TRUE)"
        ),
        {"aid": addr_id, "cid": profile_id},
    )
    await session.execute(
        text(
            "INSERT INTO store_settings "
            "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
            "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, allowed_eircode_prefixes) "
            "VALUES (1, 'Dublin Grocer', 15.00, 4.99, 0.00, 'STANDARD_23', 'BUCKET_LEVEL', "
            "TRUE, ARRAY['D02']) "
            "ON CONFLICT (id) DO UPDATE SET "
            "store_name = 'Dublin Grocer', min_order_eur = 15.00, delivery_fee_eur = 4.99, "
            "collection_fee_eur = 0.00, delivery_vat_mode = 'STANDARD_23', "
            "vat_rounding_mode = 'BUCKET_LEVEL', tax_config_confirmed = TRUE, "
            "allowed_eircode_prefixes = ARRAY['D02']"
        )
    )
    await session.execute(
        text("INSERT INTO categories (id, name, slug) VALUES (:cid, 'Dairy', 'dairy')"),
        {"cid": cat_id},
    )
    std_tax_id = uuid4()
    await session.execute(
        text(
            "INSERT INTO tax_categories (id, code, name, rate) VALUES "
            "(:tid, 'ZERO', 'Zero', 0.0000), "
            "(:stid, 'STANDARD_23', 'Standard 23%', 0.2300)"
        ),
        {"tid": tax_id, "stid": std_tax_id},
    )
    for pid, sku, name, slug, price in [
        (prod_a_id, "PG-MILK", "Milk 2L", "pg-milk", Decimal("5.00")),
        (prod_b_id, "PG-BREAD", "Sourdough", "pg-bread", Decimal("4.00")),
        (prod_sub_id, "PG-OAT", "Oat Milk 2L", "pg-oat", Decimal("3.50")),
    ]:
        await session.execute(
            text(
                "INSERT INTO products (id, category_id, tax_category_id, sku, name, slug, "
                "pricing_unit, unit_display_label, unit_price_incl_vat, deposit_amount_eur, "
                "is_active) VALUES "
                "(:id, :cid, :tid, :sku, :name, :slug, 'UNIT', 'each', :price, 0.00, TRUE)"
            ),
            {
                "id": pid,
                "cid": cat_id,
                "tid": tax_id,
                "sku": sku,
                "name": name,
                "slug": slug,
                "price": price,
            },
        )
        await session.execute(
            text(
                "INSERT INTO inventory_items "
                "(product_id, on_hand_qty, reserved_qty, low_stock_threshold) "
                "VALUES (:pid, 20.000, 0.000, 2.000)"
            ),
            {"pid": pid},
        )
    await session.execute(
        text(
            "INSERT INTO fulfilment_slots "
            "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, reserved_count) "
            "VALUES (:sid, 'DELIVERY', :sdate, :starts, :ends, :cutoff, 10, 0)"
        ),
        {
            "sid": slot_id,
            "sdate": (now + timedelta(days=1)).date(),
            "starts": now + timedelta(days=1),
            "ends": now + timedelta(days=1, hours=2),
            "cutoff": now + timedelta(hours=6),
        },
    )
    await session.execute(
        text(
            "INSERT INTO promotions (id, code, discount_type, discount_value, min_order_eur, "
            "max_uses_per_customer, starts_at, ends_at, is_active) VALUES "
            "(:pid, 'PGPROMO', 'FIXED_AMOUNT', 2.00, 10.00, 2, :starts, :ends, TRUE)"
        ),
        {"pid": promo_id, "starts": now - timedelta(days=1), "ends": now + timedelta(days=5)},
    )
    await session.execute(
        text("INSERT INTO carts (id, customer_id) VALUES (:cid, :pid)"),
        {"cid": cart_id, "pid": profile_id},
    )
    await session.execute(
        text(
            "INSERT INTO cart_items (id, cart_id, product_id, quantity, substitution_pref) VALUES "
            "(:i1, :cid, :pa, 2.000, 'ALLOW_SIMILAR'), "
            "(:i2, :cid, :pb, 2.000, 'ALLOW_SIMILAR')"
        ),
        {"i1": uuid4(), "i2": uuid4(), "cid": cart_id, "pa": prod_a_id, "pb": prod_b_id},
    )
    return {
        "cust_user_id": cust_user_id,
        "picker_user_id": picker_user_id,
        "profile_id": profile_id,
        "addr_id": addr_id,
        "slot_id": slot_id,
        "prod_a_id": prod_a_id,
        "prod_b_id": prod_b_id,
        "prod_sub_id": prod_sub_id,
        "promo_id": promo_id,
    }


async def _checkout_and_confirm(
    *,
    session_factory: Any,
    gw: _PostgresOrdersGateway,
    cust_user_id: UUID,
    slot_id: UUID,
    addr_id: UUID,
    now: datetime,
    idem_key: str,
    promo_code: str | None = None,
) -> UUID:
    checkout_svc = CheckoutService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gw,
        now_fn=lambda: now,
    )
    resp = await checkout_svc.confirm_checkout(
        cust_user_id,
        CheckoutConfirmRequest(
            fulfilment_type=FulfilmentType.DELIVERY,
            slot_id=slot_id,
            address_id=addr_id,
            promo_code=promo_code,
        ),
        idempotency_key=idem_key,
    )
    gw.intents[resp.payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=resp.payment_intent_id,
        status="succeeded",
        amount_cents=to_stripe_cents(resp.total_amount),
        currency="EUR",
        order_id_metadata=str(resp.order_id),
    )
    async with SqlAlchemyUnitOfWork(session_factory) as uow:
        repo = SqlAlchemyPaymentWebhookRepository(uow.session)
        await confirm_pending_order_payment(
            repo,
            order_id=resp.order_id,
            payment_intent_id=resp.payment_intent_id,
            now=now,
            history_reason="PG test payment confirmed",
            amount_captured_eur=resp.total_amount,
        )
        await uow.commit()
    return resp.order_id


@pytest.mark.integration
async def test_postgres_orders_picking_substitution_and_recovery_refund(
    orders_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(orders_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        orders_svc = OrdersService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        payment_svc = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            webhook_secret=orders_migrated_db.stripe_webhook_secret or "",
            now_fn=lambda: now + timedelta(minutes=5),
        )

        order_id = await _checkout_and_confirm(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=now,
            idem_key="pg-orders-k1",
        )

        detail = await orders_svc.transition_order_status(
            order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert detail.status == OrderStatus.PICKING
        by_prod = {item.product_id: item for item in detail.items}
        item_a = by_prod[ids["prod_a_id"]]
        item_b = by_prod[ids["prod_b_id"]]

        # Substitute Milk (2 x 5.00 = 10.00) with Oat Milk (2 x 3.50 = 7.00 -> €3.00 delta)
        # and short-pick Sourdough (ordered 2 @ 4.00 = 8.00, picked 1 -> €4.00 pro-rata refund)
        await orders_svc.substitute_order_item(
            order_id,
            item_a.id,
            OrderItemSubstituteRequest(substitute_product_id=ids["prod_sub_id"]),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        await orders_svc.pick_order_item(
            order_id,
            item_b.id,
            OrderItemPickRequest(action=OrderItemPickAction.PICKED, picked_qty=Decimal("1.000")),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )

        gw.fail_refund_transient = True
        packed = await orders_svc.transition_order_status(
            order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert packed.status == OrderStatus.PACKED
        assert packed.payment is not None
        assert packed.payment.refunds[0].status == RefundStatus.PENDING
        assert packed.payment.refunds[0].amount == Decimal("7.00")

        gw.fail_refund_transient = False
        # Active lease on in-flight refund prevents recovery worker from double-calling Stripe
        refund_id = packed.payment.refunds[0].id
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text(
                    "UPDATE refunds SET locked_by = 'direct:in-flight', "
                    "lease_expires_at = :future WHERE id = :rid"
                ),
                {"future": now + timedelta(minutes=15), "rid": refund_id},
            )
            await uow.commit()

        skipped = await payment_svc.recover_stale_payments()
        assert skipped.reconciled_pending_refunds == 0

        # Release lease cleanly -> recovery claims via SKIP LOCKED and completes once
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text(
                    "UPDATE refunds SET locked_by = NULL, lease_expires_at = NULL WHERE id = :rid"
                ),
                {"rid": refund_id},
            )
            await uow.commit()

        recovery = await payment_svc.recover_stale_payments()
        assert recovery.reconciled_pending_refunds == 1

        final_detail = await orders_svc.get_admin_order_detail(order_id)
        assert final_detail.payment is not None
        assert final_detail.payment.status == PaymentStatus.PARTIALLY_REFUNDED
        assert final_detail.payment.refunds[0].status == RefundStatus.SUCCEEDED

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            inv_rows = (
                await uow.session.execute(
                    text("SELECT product_id, on_hand_qty, reserved_qty FROM inventory_items")
                )
            ).all()
            inv_map = {row[0]: (row[1], row[2]) for row in inv_rows}
            assert inv_map[ids["prod_a_id"]] == (Decimal("20.000"), Decimal("0.000"))
            assert inv_map[ids["prod_b_id"]] == (Decimal("19.000"), Decimal("0.000"))
            assert inv_map[ids["prod_sub_id"]] == (Decimal("18.000"), Decimal("0.000"))

            res_rows = (
                await uow.session.execute(
                    text(
                        "SELECT product_id, status, qty "
                        "FROM stock_reservations WHERE order_id = :oid"
                    ),
                    {"oid": order_id},
                )
            ).all()
            res_map = {row[0]: (row[1], row[2]) for row in res_rows}
            assert res_map[ids["prod_a_id"]][0] == StockReservationStatus.RELEASED.value
            assert res_map[ids["prod_b_id"]] == (
                StockReservationStatus.COMMITTED.value,
                Decimal("1.000"),
            )
            assert res_map[ids["prod_sub_id"]] == (
                StockReservationStatus.COMMITTED.value,
                Decimal("2.000"),
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_customer_self_cancel_and_concurrent_picking_invariants(
    orders_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(orders_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        orders_svc = OrdersService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )

        # Scenario 1: Concurrent pick/substitute on the same item must serialize cleanly
        order_id_1 = await _checkout_and_confirm(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=now,
            idem_key="pg-concurrent-k1",
            promo_code="PGPROMO",
        )
        detail_1 = await orders_svc.transition_order_status(
            order_id_1,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        by_prod_1 = {item.product_id: item for item in detail_1.items}
        target_item_id = by_prod_1[ids["prod_a_id"]].id

        pick_task = orders_svc.pick_order_item(
            order_id_1,
            target_item_id,
            OrderItemPickRequest(action=OrderItemPickAction.OUT_OF_STOCK),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        sub_task = orders_svc.substitute_order_item(
            order_id_1,
            target_item_id,
            OrderItemSubstituteRequest(substitute_product_id=ids["prod_sub_id"]),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        results = await asyncio.gather(pick_task, sub_task, return_exceptions=True)
        successes = [r for r in results if not isinstance(r, BaseException)]
        failures = [r for r in results if isinstance(r, BaseException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert isinstance(failures[0], ConflictError)
        assert failures[0].code == "ORDER_ITEM_ALREADY_RESOLVED"

        # Now store cancels order_id_1 -> must restore ALL committed stock exactly once & free promo
        cancelled_1 = await orders_svc.transition_order_status(
            order_id_1,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.CANCELLED),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.STORE_MANAGER.value,
        )
        assert cancelled_1.status == OrderStatus.CANCELLED
        assert cancelled_1.payment is not None
        assert cancelled_1.payment.status == PaymentStatus.REFUNDED

        # Scenario 2: Re-seed cart & test concurrent CONFIRMED->PICKING vs customer self-cancel
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            cart_id_row = await uow.session.scalar(
                text("SELECT id FROM carts WHERE customer_id = :cid"),
                {"cid": ids["profile_id"]},
            )
            await uow.session.execute(
                text(
                    "INSERT INTO cart_items "
                    "(id, cart_id, product_id, quantity, substitution_pref) VALUES "
                    "(:i1, :cart_id, :pa, 2.000, 'ALLOW_SIMILAR'), "
                    "(:i2, :cart_id, :pb, 2.000, 'ALLOW_SIMILAR')"
                ),
                {
                    "i1": uuid4(),
                    "i2": uuid4(),
                    "cart_id": cart_id_row,
                    "pa": ids["prod_a_id"],
                    "pb": ids["prod_b_id"],
                },
            )
            await uow.commit()

        order_id_2 = await _checkout_and_confirm(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=now,
            idem_key="pg-concurrent-k2",
            promo_code="PGPROMO",
        )
        race_results = await asyncio.gather(
            orders_svc.cancel_customer_order(
                ids["cust_user_id"],
                order_id_2,
                CustomerOrderCancelRequest(reason="Concurrent cancel"),
            ),
            orders_svc.transition_order_status(
                order_id_2,
                AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            return_exceptions=True,
        )
        race_ok = [r for r in race_results if not isinstance(r, BaseException)]
        race_err = [r for r in race_results if isinstance(r, BaseException)]
        assert len(race_ok) == 1
        assert len(race_err) == 1
        assert isinstance(race_err[0], InvalidOrderStateTransitionError)

        # Clean up second order if picker won the race, then verify inventory & promo invariants
        post_race = await orders_svc.get_admin_order_detail(order_id_2)
        if post_race.status == OrderStatus.PICKING:
            await orders_svc.transition_order_status(
                order_id_2,
                AdminOrderStatusTransitionRequest(to_status=OrderStatus.CANCELLED),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.STORE_MANAGER.value,
            )

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            inv_rows = (
                await uow.session.execute(
                    text("SELECT product_id, on_hand_qty, reserved_qty FROM inventory_items")
                )
            ).all()
            inv_map = {row[0]: (row[1], row[2]) for row in inv_rows}
            assert inv_map[ids["prod_a_id"]] == (Decimal("20.000"), Decimal("0.000"))
            assert inv_map[ids["prod_b_id"]] == (Decimal("20.000"), Decimal("0.000"))
            assert inv_map[ids["prod_sub_id"]] == (Decimal("20.000"), Decimal("0.000"))

            slot_reserved = await uow.session.scalar(
                text("SELECT reserved_count FROM fulfilment_slots WHERE id = :sid"),
                {"sid": ids["slot_id"]},
            )
            promo_uses = await uow.session.scalar(
                text("SELECT current_uses FROM promotions WHERE id = :pid"),
                {"pid": ids["promo_id"]},
            )
            redemption_count = await uow.session.scalar(
                text("SELECT count(*) FROM promotion_redemptions"),
            )
            assert slot_reserved == 0
            assert promo_uses == 0
            assert redemption_count == 0
    finally:
        await engine.dispose()
