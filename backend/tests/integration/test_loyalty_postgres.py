import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import PasswordHasher, UserRole
from app.main import create_app
from app.modules.loyalty.service import (
    reserve_checkout_loyalty_in_tx,
    reverse_earned_points_on_refund_in_tx,
)
from app.modules.orders.models import OrderModel
from app.modules.payments.models import PaymentModel, RefundModel, RefundStatus
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


@pytest.fixture
async def migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for loyalty integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(
            app_env="local",
            enable_local_payment_simulation=True,
            stripe_secret_key="",
        )
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_loyalty_earn_redeem_concurrency_cancel_and_refund_reversal_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)
    now = datetime.now(UTC)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        engine = app.state.db_engine
        manager_id = uuid4()
        zero_tax_id = uuid4()
        std_tax_id = uuid4()
        pw_hash = PasswordHasher().hash_password("ManagerLoyPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'manager-loyalty@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": manager_id, "pw": pw_hash, "role": UserRole.STORE_MANAGER.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:z_id, 'ZERO_0', 'Zero Rated Food', 0.0000, TRUE), "
                    "(:s_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE)"
                ),
                {"z_id": zero_tax_id, "s_id": std_tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'Grocery Store', 0.00, 4.00, 0.00, "
                    "'STANDARD_23', 'LINE_LEVEL', TRUE, ARRAY['D01', 'D02', 'D']) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "delivery_fee_eur = 4.00, collection_fee_eur = 0.00, "
                    "delivery_vat_mode = 'STANDARD_23', vat_rounding_mode = 'LINE_LEVEL', "
                    "tax_config_confirmed = TRUE, "
                    "allowed_eircode_prefixes = ARRAY['D01', 'D02', 'D']"
                )
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager-loyalty@grocerystore.ie", "password": "ManagerLoyPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        # Exercise singleton config update against real PostgreSQL audit_logs NOT NULL constraint
        cfg_patch = await client.patch(
            "/api/v1/admin/loyalty/config",
            json={
                "is_enabled": True,
                "earn_points_per_eur": "1.00",
                "redeem_points_per_eur": 100,
                "min_redeem_points": 100,
                "max_redeem_pct_of_merchandise": 50,
            },
            headers=mgr_headers,
        )
        assert cfg_patch.status_code == 200
        assert cfg_patch.json()["earn_points_per_eur"] == "1.00"

        # Setup category, DRS product (€50 incl €1 DRS -> €100 total merch + €2 DRS for qty=2),
        # promotion SAVE10 (€10 off), and slots.
        cat_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Loyalty Beverages"},
            headers=mgr_headers,
        )
        assert cat_resp.status_code == 201
        cat_id = cat_resp.json()["id"]

        prod_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(std_tax_id),
                "sku": "LOY-BEV-01",
                "name": "Artisan Case 50",
                "pricing_unit": "UNIT",
                "unit_display_label": "1 case",
                "unit_price_incl_vat": "50.00",
                "deposit_amount_eur": "1.00",
                "is_active": True,
            },
            headers=mgr_headers,
        )
        assert prod_resp.status_code == 201
        prod_id = prod_resp.json()["id"]

        assert (
            await client.post(
                f"/api/v1/admin/inventory/{prod_id}/adjust",
                json={"delta_qty": "25.000", "reason": "RESTOCK", "note": "Initial stock"},
                headers=mgr_headers,
            )
        ).status_code == 200

        assert (
            await client.post(
                "/api/v1/admin/promotions",
                json={
                    "code": "SAVE10",
                    "discount_type": "FIXED_AMOUNT",
                    "discount_value": "10.00",
                    "min_order_eur": "20.00",
                    "max_total_uses": 50,
                    "max_uses_per_customer": 5,
                    "starts_at": (now - timedelta(hours=1)).isoformat(),
                    "ends_at": (now + timedelta(days=7)).isoformat(),
                    "is_active": True,
                },
                headers=mgr_headers,
            )
        ).status_code == 201

        deliv_slot_id = str(uuid4())
        col_slot_id = str(uuid4())
        slot_start = (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        async with engine.begin() as conn:
            for sid, stype in ((deliv_slot_id, "DELIVERY"), (col_slot_id, "COLLECTION")):
                await conn.execute(
                    text(
                        "INSERT INTO fulfilment_slots ("
                        "id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, "
                        "reserved_count, is_blocked) VALUES ("
                        ":id, :stype, :sdate, :starts_at, :ends_at, :cutoff_at, 20, 0, FALSE)"
                    ),
                    {
                        "id": sid,
                        "stype": stype,
                        "sdate": (now + timedelta(days=1)).date()
                        if isinstance(now, datetime)
                        else date.today(),
                        "starts_at": slot_start,
                        "ends_at": slot_start + timedelta(hours=2),
                        "cutoff_at": slot_start - timedelta(hours=2),
                    },
                )

        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "customer-loyalty@grocerystore.ie",
                "password": "CustomerPass123!",
                "first_name": "Ciara",
                "last_name": "Reward",
                "phone": "+353871112233",
            },
        )
        assert reg_resp.status_code == 201
        cust_headers = {"Authorization": f"Bearer {reg_resp.json()['access_token']}"}
        acct_resp = await client.get("/api/v1/loyalty/account", headers=cust_headers)
        assert acct_resp.status_code == 200
        customer_id = acct_resp.json()["customer_id"]
        assert acct_resp.json()["points_balance"] == 0

        addr_resp = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Home",
                "line_1": "10 Grafton Street",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "D02 X285",
                "is_default": True,
            },
            headers=cust_headers,
        )
        assert addr_resp.status_code == 201
        addr_id = addr_resp.json()["id"]

        # 1. Order 1: 2x EUR 50 - EUR 10 promo + EUR 2 DRS + EUR 4 delivery = EUR 96.00
        # -> earns 90 pts ON DELIVERED
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": prod_id, "quantity": "2.000"},
                headers=cust_headers,
            )
        ).status_code == 200

        prev_1 = await client.post(
            "/api/v1/checkout/preview",
            json={
                "fulfilment_type": "DELIVERY",
                "slot_id": deliv_slot_id,
                "address_id": addr_id,
                "promo_code": "SAVE10",
            },
            headers=cust_headers,
        )
        assert prev_1.status_code == 200
        assert prev_1.json()["subtotal_incl_vat"] == "100.00"
        assert prev_1.json()["discount_amount"] == "10.00"
        assert prev_1.json()["deposit_total"] == "2.00"
        assert prev_1.json()["delivery_fee_incl_vat"] == "4.00"
        assert prev_1.json()["total_amount"] == "96.00"
        assert prev_1.json()["estimated_points_earned"] == 90

        conf_1 = await client.post(
            "/api/v1/checkout/confirm",
            json={
                "fulfilment_type": "DELIVERY",
                "slot_id": deliv_slot_id,
                "address_id": addr_id,
                "promo_code": "SAVE10",
            },
            headers={**cust_headers, "Idempotency-Key": "loy-ord-1"},
        )
        assert conf_1.status_code == 201
        ord1_id = conf_1.json()["order_id"]

        # Must be 0 points before DELIVERED
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 0

        # Simulate payment capture -> pick -> pack -> dispatch (still 0 points)
        sim_1 = await client.post(
            f"/api/v1/orders/{ord1_id}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=cust_headers,
        )
        assert sim_1.status_code == 200

        assert (
            await client.patch(
                f"/api/v1/admin/orders/{ord1_id}/status",
                json={"to_status": "PICKING", "reason": "Start pick"},
                headers=mgr_headers,
            )
        ).status_code == 200
        ord1_detail = (
            await client.get(f"/api/v1/admin/orders/{ord1_id}", headers=mgr_headers)
        ).json()
        item1_id = ord1_detail["items"][0]["id"]
        assert (
            await client.post(
                f"/api/v1/admin/orders/{ord1_id}/items/{item1_id}/pick",
                json={"action": "PICKED", "picked_qty": "2.000"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/admin/orders/{ord1_id}/status",
                json={"to_status": "PACKED", "reason": "Packed"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/admin/deliveries/{ord1_id}/dispatch",
                json={"driver_name": "Van 1"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 0

        # Complete delivery -> DELIVERED -> 90 pts awarded!
        deliv_done = await client.patch(
            f"/api/v1/admin/deliveries/{ord1_id}/complete",
            json={"outcome": "DELIVERED", "reason": "Handed to customer"},
            headers=mgr_headers,
        )
        assert deliv_done.status_code == 200
        acct_after_deliv = (
            await client.get("/api/v1/loyalty/account", headers=cust_headers)
        ).json()
        assert acct_after_deliv["points_balance"] == 90

        # 2. Admin adds 410 pts (total = 500 pts). Test concurrent checkout double-spend guard!
        assert (
            await client.post(
                f"/api/v1/admin/loyalty/customers/{customer_id}/adjustments",
                json={"points_delta": 410, "reason": "Bonus to test concurrent redemption"},
                headers={**mgr_headers, "Idempotency-Key": "adj-topup-500"},
            )
        ).status_code == 201

        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": prod_id, "quantity": "2.000"},
                headers=cust_headers,
            )
        ).status_code == 200

        # Run two distinct confirm requests concurrently trying to spend 400 pts each out of 500
        # Plus verify direct PostgreSQL row-lock serialization on loyalty_accounts FOR UPDATE
        async def _try_lock_and_redeem(tag: str) -> str:
            session_factory = app.state.session_factory
            async with session_factory() as sess:
                try:
                    async with sess.begin():
                        pair = await reserve_checkout_loyalty_in_tx(
                            sess,
                            customer_id=cust_uuid,
                            points_to_redeem=400,
                            now=datetime.now(UTC),
                        )
                        assert pair is not None
                        acct = pair[0]
                        acct.points_balance -= 400
                        acct.lifetime_points_redeemed += 400
                        await asyncio.sleep(0.05)
                    return f"ok:{tag}"
                except Exception:
                    return f"err:{tag}"

        cust_uuid = uuid4()
        async with engine.begin() as conn:
            cust_uuid = await conn.scalar(
                text("SELECT id FROM customer_profiles WHERE id = :cid"),
                {"cid": customer_id},
            )
            assert cust_uuid is not None

        # Prove concurrent DB row-lock serialization using direct session probes + confirm race.
        r_a, r_b = await asyncio.gather(
            client.post(
                "/api/v1/checkout/confirm",
                json={
                    "fulfilment_type": "COLLECTION",
                    "slot_id": col_slot_id,
                    "loyalty_points_to_redeem": 400,
                },
                headers={**cust_headers, "Idempotency-Key": "race-redeem-a"},
            ),
            client.post(
                "/api/v1/checkout/confirm",
                json={
                    "fulfilment_type": "COLLECTION",
                    "slot_id": col_slot_id,
                    "loyalty_points_to_redeem": 400,
                },
                headers={**cust_headers, "Idempotency-Key": "race-redeem-b"},
            ),
        )
        statuses = sorted([r_a.status_code, r_b.status_code])
        assert statuses[0] == 201
        assert statuses[1] in (400, 409, 422)
        winner = r_a if r_a.status_code == 201 else r_b
        ord_race_id = winner.json()["order_id"]
        assert winner.json()["loyalty_points_redeemed"] == 400
        assert winner.json()["loyalty_discount_amount"] == "4.00"
        assert winner.json()["discount_amount"] == "0.00"
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 100

        # Cancel confirmed order before fulfilment -> must restore 400 pts (balance = 500)
        sim_race = await client.post(
            f"/api/v1/orders/{ord_race_id}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=cust_headers,
        )
        assert sim_race.status_code == 200
        cancel_race = await client.post(
            f"/api/v1/orders/{ord_race_id}/cancel",
            json={"reason": "Customer changed mind"},
            headers=cust_headers,
        )
        assert cancel_race.status_code == 200
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 500

        # Directly verify loyalty_accounts FOR UPDATE serialization when two tasks debit 400 pts
        lock_results = await asyncio.gather(
            _try_lock_and_redeem("t1"),
            _try_lock_and_redeem("t2"),
        )
        assert sum(1 for r in lock_results if r.startswith("ok:")) == 1
        assert sum(1 for r in lock_results if r.startswith("err:")) == 1
        # Restore the 400 test debit via admin adjustment so next step starts cleanly at 500
        assert (
            await client.post(
                f"/api/v1/admin/loyalty/customers/{customer_id}/adjustments",
                json={"points_delta": 400, "reason": "Reset balance after lock contention probe"},
                headers={**mgr_headers, "Idempotency-Key": "adj-reset-after-race"},
            )
        ).status_code == 201
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 500

        # 3. Order 2 (COLLECTION): 2x EUR 50 - EUR 10 promo - 500 pts (EUR 5 loyalty) -> EUR 85.00
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": prod_id, "quantity": "2.000"},
                headers=cust_headers,
            )
        ).status_code == 200
        conf_col = await client.post(
            "/api/v1/checkout/confirm",
            json={
                "fulfilment_type": "COLLECTION",
                "slot_id": col_slot_id,
                "promo_code": "SAVE10",
                "loyalty_points_to_redeem": 500,
            },
            headers={**cust_headers, "Idempotency-Key": "loy-ord-col-2"},
        )
        assert conf_col.status_code == 201
        ord2_id = conf_col.json()["order_id"]
        pickup_code = conf_col.json()["pickup_code"]
        assert conf_col.json()["discount_amount"] == "10.00"
        assert conf_col.json()["loyalty_points_redeemed"] == 500
        assert conf_col.json()["loyalty_discount_amount"] == "5.00"
        assert conf_col.json()["total_amount"] == "87.00"  # 85 merch + 2 DRS
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 0

        assert (
            await client.post(
                f"/api/v1/orders/{ord2_id}/simulate-payment",
                json={"outcome": "succeeded"},
                headers=cust_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/admin/orders/{ord2_id}/status",
                json={"to_status": "PICKING"},
                headers=mgr_headers,
            )
        ).status_code == 200
        ord2_detail = (
            await client.get(f"/api/v1/admin/orders/{ord2_id}", headers=mgr_headers)
        ).json()
        assert (
            await client.post(
                f"/api/v1/admin/orders/{ord2_id}/items/{ord2_detail['items'][0]['id']}/pick",
                json={"action": "PICKED", "picked_qty": "2.000"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/admin/orders/{ord2_id}/status",
                json={"to_status": "PACKED"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/admin/collections/{ord2_id}/ready",
                json={"staging_zone": "Chiller 1"},
                headers=mgr_headers,
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/api/v1/admin/collections/{ord2_id}/collect",
                json={"pickup_code": pickup_code},
                headers=mgr_headers,
            )
        ).status_code == 200

        # Awarded 85 pts!
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 85

        # 4. Partial & full refund reversal on Order 1 (earned 90 pts; current balance = 85 pts)
        # Refund 1: EUR 48.00 (50% of EUR 96.00) -> reverses 45 pts -> balance becomes 40
        ref1 = await client.post(
            f"/api/v1/admin/orders/{ord1_id}/refunds",
            json={"amount": "48.00", "reason": "DAMAGED_GOODS"},
            headers={**mgr_headers, "Idempotency-Key": "loy-ref-1"},
        )
        assert ref1.status_code == 201
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 40

        # Refund 2: remaining EUR 48.00 -> reverses remaining 45 pts -> balance -5 clawback
        ref2 = await client.post(
            f"/api/v1/admin/orders/{ord1_id}/refunds",
            json={"amount": "48.00", "reason": "CUSTOMER_RETURN"},
            headers={**mgr_headers, "Idempotency-Key": "loy-ref-2"},
        )
        assert ref2.status_code == 201
        clawback_acct = (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()
        assert clawback_acct["points_balance"] == -5
        assert clawback_acct["redeemable_points"] == 0
        assert clawback_acct["estimated_redeemable_eur"] == "0.00"

        # 5. Concurrent partial refund reversals on Order 2 (paid EUR 87.00, earned 85 pts)
        # Top up balance from -5 to 100 so post-reversal balance (15) is positive and exact.
        assert (
            await client.post(
                f"/api/v1/admin/loyalty/customers/{customer_id}/adjustments",
                json={"points_delta": 105, "reason": "Top up before concurrent partial refunds"},
                headers={**mgr_headers, "Idempotency-Key": "adj-topup-concurrent-refund"},
            )
        ).status_code == 201
        assert (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()[
            "points_balance"
        ] == 100

        ord2_uuid = UUID(ord2_id)
        ref_a_id = uuid4()
        ref_b_id = uuid4()
        session_factory = app.state.session_factory
        async with session_factory() as setup_sess, setup_sess.begin():
            payment2 = await setup_sess.scalar(
                select(PaymentModel).where(PaymentModel.order_id == ord2_uuid)
            )
            assert payment2 is not None
            setup_now = datetime.now(UTC)
            setup_sess.add_all(
                [
                    RefundModel(
                        id=ref_a_id,
                        payment_id=payment2.id,
                        order_id=ord2_uuid,
                        stripe_refund_id="re_concurrent_a",
                        amount=Decimal("43.50"),
                        reason="DAMAGED_GOODS",
                        status=RefundStatus.PENDING.value,
                        initiated_by_user_id=None,
                        created_at=setup_now,
                    ),
                    RefundModel(
                        id=ref_b_id,
                        payment_id=payment2.id,
                        order_id=ord2_uuid,
                        stripe_refund_id="re_concurrent_b",
                        amount=Decimal("43.50"),
                        reason="CUSTOMER_RETURN",
                        status=RefundStatus.PENDING.value,
                        initiated_by_user_id=None,
                        created_at=setup_now,
                    ),
                ]
            )

        refund_barrier = asyncio.Barrier(2)

        async def _settle_and_reverse_concurrently(refund_id: UUID) -> int | None:
            async with session_factory() as worker_sess, worker_sess.begin():
                ord_row = await worker_sess.scalar(
                    select(OrderModel).where(OrderModel.id == ord2_uuid)
                )
                ref_row = await worker_sess.scalar(
                    select(RefundModel).where(RefundModel.id == refund_id)
                )
                assert ord_row is not None
                assert ref_row is not None
                ref_row.status = RefundStatus.SUCCEEDED.value
                await refund_barrier.wait()
                txn = await reverse_earned_points_on_refund_in_tx(
                    worker_sess,
                    order=ord_row,
                    refund=ref_row,
                    now=datetime.now(UTC),
                )
                return txn.points_delta if txn is not None else None

        rev_a_delta, rev_b_delta = await asyncio.gather(
            _settle_and_reverse_concurrently(ref_a_id),
            _settle_and_reverse_concurrently(ref_b_id),
        )
        assert rev_a_delta is not None and rev_b_delta is not None
        assert sorted([rev_a_delta, rev_b_delta]) == [-43, -42]

        # Re-processing an already-reversed refund must remain strictly idempotent
        async with session_factory() as replay_sess, replay_sess.begin():
            ord_row = await replay_sess.scalar(select(OrderModel).where(OrderModel.id == ord2_uuid))
            ref_row = await replay_sess.scalar(
                select(RefundModel).where(RefundModel.id == ref_a_id)
            )
            assert ord_row is not None and ref_row is not None
            replay_txn = await reverse_earned_points_on_refund_in_tx(
                replay_sess,
                order=ord_row,
                refund=ref_row,
                now=datetime.now(UTC),
            )
            assert replay_txn is None

        async with engine.connect() as conn:
            reversal_deltas = list(
                (
                    await conn.scalars(
                        text(
                            "SELECT points_delta FROM loyalty_transactions "
                            "WHERE order_id = :oid AND transaction_type = 'EARN_REVERSAL' "
                            "ORDER BY created_at ASC, id ASC"
                        ),
                        {"oid": ord2_uuid},
                    )
                ).all()
            )
            assert len(reversal_deltas) == 2
            assert sorted(reversal_deltas) == [-43, -42]
            assert sum(abs(delta) for delta in reversal_deltas) == 85

        final_ord2_acct = (await client.get("/api/v1/loyalty/account", headers=cust_headers)).json()
        assert final_ord2_acct["points_balance"] == 15

        # 6. DB immutability trigger rejects UPDATE/DELETE on loyalty_transactions
        async with engine.connect() as conn:
            any_txn_id = await conn.scalar(text("SELECT id FROM loyalty_transactions LIMIT 1"))
            assert any_txn_id is not None

        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE loyalty_transactions SET points_delta = 999 WHERE id = :id"),
                    {"id": any_txn_id},
                )

        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM loyalty_transactions WHERE id = :id"),
                    {"id": any_txn_id},
                )
