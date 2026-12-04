from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.config import Settings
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
from app.modules.payments.service import PaymentLifecycleService
from app.modules.slots.models import FulfilmentType
from sqlalchemy import text

from tests.integration.test_payments_postgres import _PostgresStripeGateway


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
            from app.core.exceptions import ExternalServiceUnavailableError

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
            "(id, vat_rounding_mode, delivery_vat_mode, tax_config_confirmed) VALUES "
            "(1, 'BUCKET', 'STANDARD_23', TRUE)"
        )
    )
    await session.execute(
        text("INSERT INTO categories (id, name, slug) VALUES (:cid, 'Dairy', 'dairy')"),
        {"cid": cat_id},
    )
    await session.execute(
        text(
            "INSERT INTO tax_categories (id, code, name, rate) "
            "VALUES (:tid, 'ZERO', 'Zero', 0.0000)"
        ),
        {"tid": tax_id},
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
            "INSERT INTO delivery_zones "
            "(id, eircode_prefix, zone_name, delivery_fee_eur, min_order_eur, is_active) "
            "VALUES (:zid, 'D02', 'Dublin 2', 4.99, 15.00, TRUE)"
        ),
        {"zid": uuid4()},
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


@pytest.mark.integration
async def test_postgres_orders_picking_substitution_and_recovery_refund(
    migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        orders_svc = OrdersService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        payment_svc = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gw,
            webhook_secret=migrated_db.stripe_webhook_secret or "",
            now_fn=lambda: now + timedelta(minutes=5),
        )

        # 1. Confirm checkout & settle payment -> CONFIRMED
        checkout_resp = await checkout_svc.confirm_checkout(
            ids["cust_user_id"],
            CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=ids["slot_id"],
                address_id=ids["addr_id"],
            ),
            idempotency_key="pg-orders-k1",
        )
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            # Confirm via payment_intent succeeded path using stored intent
            gw.intents[checkout_resp.payment_intent_id] = StripePaymentIntentSnapshot(
                payment_intent_id=checkout_resp.payment_intent_id,
                status="succeeded",
                amount_cents=to_stripe_cents(checkout_resp.total_amount),
                currency="EUR",
                order_id_metadata=str(checkout_resp.order_id),
            )
            from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
            from app.modules.payments.transitions import confirm_pending_order_payment

            repo = SqlAlchemyPaymentWebhookRepository(uow.session)
            await confirm_pending_order_payment(
                repo,
                order_id=checkout_resp.order_id,
                payment_intent_id=checkout_resp.payment_intent_id,
                now=now,
                history_reason="PG test payment confirmed",
                amount_captured_eur=checkout_resp.total_amount,
            )
            await uow.commit()

        # 2. Transition CONFIRMED -> PICKING
        detail = await orders_svc.transition_order_status(
            checkout_resp.order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert detail.status == OrderStatus.PICKING
        by_prod = {item.product_id: item for item in detail.items}
        item_a = by_prod[ids["prod_a_id"]]
        item_b = by_prod[ids["prod_b_id"]]

        # 3. Substitute Milk (2 x 5.00 = 10.00) with Oat Milk (2 x 3.50 = 7.00 -> €3.00 delta)
        #    and mark Sourdough (2 x 4.00 = 8.00) OUT_OF_STOCK
        await orders_svc.substitute_order_item(
            checkout_resp.order_id,
            item_a.id,
            OrderItemSubstituteRequest(substitute_product_id=ids["prod_sub_id"]),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        await orders_svc.pick_order_item(
            checkout_resp.order_id,
            item_b.id,
            OrderItemPickRequest(action=OrderItemPickAction.OUT_OF_STOCK),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )

        # 4. Pack while Stripe refund transiently fails -> PACKED with PENDING refund, then recover!
        gw.fail_refund_transient = True
        packed = await orders_svc.transition_order_status(
            checkout_resp.order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert packed.status == OrderStatus.PACKED
        assert packed.payment is not None
        assert packed.payment.refunds[0].status == RefundStatus.PENDING
        assert packed.payment.refunds[0].amount == Decimal("11.00")

        gw.fail_refund_transient = False
        recovery = await payment_svc.recover_stale_payments()
        assert recovery.reconciled_pending_refunds == 1

        final_detail = await orders_svc.get_admin_order_detail(checkout_resp.order_id)
        assert final_detail.payment is not None
        assert final_detail.payment.status == PaymentStatus.PARTIALLY_REFUNDED
        assert final_detail.payment.refunds[0].status == RefundStatus.SUCCEEDED

        # Verify Postgres inventory_items, stock_reservations, and substitution_records
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            inv_rows = (
                await uow.session.execute(
                    text("SELECT product_id, on_hand_qty, reserved_qty FROM inventory_items")
                )
            ).all()
            inv_map = {row[0]: (row[1], row[2]) for row in inv_rows}
            assert inv_map[ids["prod_a_id"]] == (Decimal("20.000"), Decimal("0.000"))
            assert inv_map[ids["prod_b_id"]] == (Decimal("20.000"), Decimal("0.000"))
            assert inv_map[ids["prod_sub_id"]] == (Decimal("18.000"), Decimal("0.000"))

            res_rows = (
                await uow.session.execute(
                    text("SELECT product_id, status FROM stock_reservations WHERE order_id = :oid"),
                    {"oid": checkout_resp.order_id},
                )
            ).all()
            res_map = {row[0]: row[1] for row in res_rows}
            assert res_map[ids["prod_a_id"]] == StockReservationStatus.RELEASED.value
            assert res_map[ids["prod_b_id"]] == StockReservationStatus.RELEASED.value
            assert res_map[ids["prod_sub_id"]] == StockReservationStatus.COMMITTED.value
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_customer_self_cancel_releases_slot_stock_and_promo_redemption(
    migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        orders_svc = OrdersService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )

        checkout_resp = await checkout_svc.confirm_checkout(
            ids["cust_user_id"],
            CheckoutConfirmRequest(
                fulfilment_type=FulfilmentType.DELIVERY,
                slot_id=ids["slot_id"],
                address_id=ids["addr_id"],
                promo_code="PGPROMO",
            ),
            idempotency_key="pg-cancel-k1",
        )
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
            from app.modules.payments.transitions import confirm_pending_order_payment

            repo = SqlAlchemyPaymentWebhookRepository(uow.session)
            await confirm_pending_order_payment(
                repo,
                order_id=checkout_resp.order_id,
                payment_intent_id=checkout_resp.payment_intent_id,
                now=now,
                history_reason="PG test payment confirmed",
                amount_captured_eur=checkout_resp.total_amount,
            )
            await uow.commit()

        cancelled = await orders_svc.cancel_customer_order(
            ids["cust_user_id"],
            checkout_resp.order_id,
            CustomerOrderCancelRequest(reason="Need earlier slot"),
        )
        assert cancelled.status == OrderStatus.CANCELLED
        assert cancelled.payment is not None
        assert cancelled.payment.status == PaymentStatus.REFUNDED

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            slot_reserved = await uow.session.scalar(
                text("SELECT reserved_count FROM fulfilment_slots WHERE id = :sid"),
                {"sid": ids["slot_id"]},
            )
            promo_uses = await uow.session.scalar(
                text("SELECT current_uses FROM promotions WHERE id = :pid"),
                {"pid": ids["promo_id"]},
            )
            redemption_count = await uow.session.scalar(
                text("SELECT count(*) FROM promotion_redemptions WHERE order_id = :oid"),
                {"oid": checkout_resp.order_id},
            )
            assert slot_reserved == 0
            assert promo_uses == 0
            assert redemption_count == 0
    finally:
        await engine.dispose()
