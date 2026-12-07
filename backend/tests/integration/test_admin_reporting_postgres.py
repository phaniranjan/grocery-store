import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.security import PasswordHasher, UserRole
from app.main import create_app
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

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
    """Reset and upgrade PostgreSQL 16 schema cleanly for reporting integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_admin_reporting_low_stock_daily_sales_and_vat_reconcile_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        engine = app.state.db_engine
        now = datetime.now(UTC)
        today = now.date()
        yesterday = today - timedelta(days=1)
        yesterday_ts = datetime.combine(yesterday, datetime.min.time(), tzinfo=UTC) + timedelta(
            hours=14
        )
        today_ts = datetime.combine(today, datetime.min.time(), tzinfo=UTC) + timedelta(hours=10)

        mgr_id = uuid4()
        picker_id = uuid4()
        cust_user_id = uuid4()
        cust_profile_id = uuid4()
        slot_id = uuid4()
        cat_id = uuid4()
        tax_std_id = uuid4()
        tax_zero_id = uuid4()
        prod_low_id = uuid4()
        prod_zero_id = uuid4()
        prod_inactive_low_id = uuid4()
        prod_healthy_id = uuid4()

        pw_hash = PasswordHasher().hash_password("ReportPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) VALUES "
                    "(:m_id, 'mgr-rep@grocerystore.ie', :pw, :m_role, TRUE), "
                    "(:p_id, 'pick-rep@grocerystore.ie', :pw, :p_role, TRUE), "
                    "(:c_id, 'cust-rep@grocerystore.ie', :pw, :c_role, TRUE)"
                ),
                {
                    "m_id": mgr_id,
                    "m_role": UserRole.STORE_MANAGER.value,
                    "p_id": picker_id,
                    "p_role": UserRole.PICKER_STAFF.value,
                    "c_id": cust_user_id,
                    "c_role": UserRole.CUSTOMER.value,
                    "pw": pw_hash,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles (id, user_id, first_name, last_name, phone) "
                    "VALUES (:cp_id, :u_id, 'Ciara', 'Murphy', '+353871112233')"
                ),
                {"cp_id": cust_profile_id, "u_id": cust_user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:cat_id, 'Cold Drinks & Dairy', 'cold-drinks-dairy', 1, TRUE)"
                ),
                {"cat_id": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:std_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE), "
                    "(:zero_id, 'ZERO_0', 'Zero 0%', 0.0000, TRUE)"
                ),
                {"std_id": tax_std_id, "zero_id": tax_zero_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products ("
                    "id, category_id, tax_category_id, sku, name, slug, "
                    "pricing_unit, unit_display_label, unit_price_incl_vat, "
                    "deposit_amount_eur, is_active) VALUES "
                    "(:p1, :cat, :std, 'LOW-COL-01', 'Craft Cola 4x330ml', "
                    "'craft-cola', 'UNIT', '4pk', 6.15, 0.60, TRUE), "
                    "(:p2, :cat, :zero, 'OUT-MLK-02', 'Organic Milk 1L', "
                    "'organic-milk', 'UNIT', '1L', 2.00, 0.00, TRUE), "
                    "(:p3, :cat, :zero, 'OLD-TEA-03', 'Retired Tea 80s', "
                    "'retired-tea', 'UNIT', '80pk', 3.50, 0.00, FALSE), "
                    "(:p4, :cat, :zero, 'OK-OAT-04', 'Irish Oats 1kg', "
                    "'irish-oats', 'UNIT', '1kg', 2.50, 0.00, TRUE)"
                ),
                {
                    "p1": prod_low_id,
                    "p2": prod_zero_id,
                    "p3": prod_inactive_low_id,
                    "p4": prod_healthy_id,
                    "cat": cat_id,
                    "std": tax_std_id,
                    "zero": tax_zero_id,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items "
                    "(product_id, on_hand_qty, reserved_qty, low_stock_threshold) VALUES "
                    "(:p1, 4.000, 1.000, 6.000), "
                    "(:p2, 2.000, 2.000, 5.000), "
                    "(:p3, 0.000, 0.000, 4.000), "
                    "(:p4, 25.000, 0.000, 5.000)"
                ),
                {
                    "p1": prod_low_id,
                    "p2": prod_zero_id,
                    "p3": prod_inactive_low_id,
                    "p4": prod_healthy_id,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots ("
                    "id, slot_type, slot_date, starts_at, ends_at, cutoff_at, "
                    "max_orders, reserved_count) VALUES "
                    "(:slot_id, 'DELIVERY', :slot_date, :starts_at, :ends_at, :cutoff_at, "
                    "20, 2)"
                ),
                {
                    "slot_id": slot_id,
                    "slot_date": today + timedelta(days=1),
                    "starts_at": datetime.combine(
                        today + timedelta(days=1), datetime.min.time(), tzinfo=UTC
                    )
                    + timedelta(hours=10),
                    "ends_at": datetime.combine(
                        today + timedelta(days=1), datetime.min.time(), tzinfo=UTC
                    )
                    + timedelta(hours=12),
                    "cutoff_at": now + timedelta(hours=12),
                },
            )

            # Order 1 (Yesterday, settled):
            # - STANDARD_23 line: net 10.00 (12.30 - 2.30 disc), VAT 1.87, DRS 0.60
            # - ZERO_0 line: net 4.00, VAT 0.00, DRS 0.00
            # - Delivery fee: 4.99 incl VAT, delivery VAT 0.93
            # - Totals: vat_total=2.80, total=19.59
            ord1_id = uuid4()
            pay1_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO orders ("
                    "id, order_number, customer_id, slot_id, fulfilment_type, status, "
                    "subtotal_incl_vat, discount_amount, delivery_fee_incl_vat, delivery_fee_vat, "
                    "deposit_total, vat_total, total_amount, created_at, updated_at) VALUES "
                    "(:oid, 'GS-2026-1001', :cp, :slot, 'DELIVERY', 'PARTIALLY_REFUNDED', "
                    "16.30, 2.30, 4.99, 0.93, 0.60, 2.80, 19.59, :ts, :ts)"
                ),
                {"oid": ord1_id, "cp": cust_profile_id, "slot": slot_id, "ts": yesterday_ts},
            )
            await conn.execute(
                text(
                    "INSERT INTO order_items ("
                    "id, order_id, product_id, product_name_snapshot, sku_snapshot, "
                    "tax_category_code_snapshot, pricing_unit, ordered_qty, unit_price_incl_vat, "
                    "discount_allocated, vat_rate, vat_amount, deposit_amount, line_total, "
                    "substitution_pref) VALUES "
                    "(:i1, :oid, :p1, 'Craft Cola 4x330ml', 'LOW-COL-01', 'STANDARD_23', "
                    "'UNIT', 2.000, 6.15, 2.30, 0.2300, 1.87, 0.60, 10.60, 'ALLOW_SIMILAR'), "
                    "(:i2, :oid, :p2, 'Organic Milk 1L', 'OUT-MLK-02', 'ZERO_0', "
                    "'UNIT', 2.000, 2.00, 0.00, 0.0000, 0.00, 0.00, 4.00, 'ALLOW_SIMILAR')"
                ),
                {
                    "i1": uuid4(),
                    "i2": uuid4(),
                    "oid": ord1_id,
                    "p1": prod_low_id,
                    "p2": prod_zero_id,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO payments ("
                    "id, order_id, stripe_payment_intent_id, status, "
                    "amount_authorized, amount_captured, amount_refunded, "
                    "currency, created_at, updated_at) VALUES "
                    "(:pid, :oid, 'pi_rep_1', 'PARTIALLY_REFUNDED', "
                    "19.59, 19.59, 4.00, 'EUR', :ts, :ts)"
                ),
                {"pid": pay1_id, "oid": ord1_id, "ts": yesterday_ts},
            )
            await conn.execute(
                text(
                    "INSERT INTO refunds ("
                    "id, payment_id, order_id, stripe_refund_id, amount, reason, status, "
                    "created_at) VALUES "
                    "(:rid, :pid, :oid, 're_rep_1', 4.00, 'OUT_OF_STOCK', 'SUCCEEDED', :ts)"
                ),
                {"rid": uuid4(), "pid": pay1_id, "oid": ord1_id, "ts": today_ts},
            )

            # Order 2 (Today, unpaid PENDING_PAYMENT - must be excluded from sales and VAT)
            ord2_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO orders ("
                    "id, order_number, customer_id, slot_id, fulfilment_type, status, "
                    "subtotal_incl_vat, discount_amount, delivery_fee_incl_vat, delivery_fee_vat, "
                    "deposit_total, vat_total, total_amount, created_at, updated_at) VALUES "
                    "(:oid, 'GS-2026-1002', :cp, :slot, 'COLLECTION', 'PENDING_PAYMENT', "
                    "10.00, 0.00, 0.00, 0.00, 0.00, 1.87, 10.00, :ts, :ts)"
                ),
                {"oid": ord2_id, "cp": cust_profile_id, "slot": slot_id, "ts": today_ts},
            )
            await conn.execute(
                text(
                    "INSERT INTO payments ("
                    "id, order_id, stripe_payment_intent_id, status, "
                    "amount_authorized, amount_captured, amount_refunded, "
                    "currency, created_at, updated_at) VALUES "
                    "(:pid, :oid, 'pi_rep_unpaid', 'REQUIRES_PAYMENT', "
                    "10.00, 0.00, 0.00, 'EUR', :ts, :ts)"
                ),
                {"pid": uuid4(), "oid": ord2_id, "ts": today_ts},
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "mgr-rep@grocerystore.ie", "password": "ReportPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        picker_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "pick-rep@grocerystore.ie", "password": "ReportPass123!"},
        )
        assert picker_login.status_code == 200
        picker_headers = {"Authorization": f"Bearer {picker_login.json()['access_token']}"}

        assert (
            await client.get("/api/v1/admin/reports/low-stock", headers=picker_headers)
        ).status_code == 403

        low_resp = await client.get("/api/v1/admin/reports/low-stock", headers=mgr_headers)
        assert low_resp.status_code == 200
        low_body = low_resp.json()
        assert low_body["summary"] == {
            "total_low_stock": 3,
            "active_low_stock_count": 2,
            "inactive_low_stock_count": 1,
            "out_of_stock_count": 2,
        }
        assert [item["sku"] for item in low_body["items"]] == ["OUT-MLK-02", "LOW-COL-01"]
        assert low_body["items"][0]["shortfall_qty"] == "5.000"

        like_escaped = await client.get(
            "/api/v1/admin/reports/low-stock?q=%25", headers=mgr_headers
        )
        assert like_escaped.status_code == 200
        assert like_escaped.json()["total"] == 0

        sales_resp = await client.get(
            f"/api/v1/admin/reports/daily-sales?from={yesterday.isoformat()}&to={today.isoformat()}",
            headers=mgr_headers,
        )
        assert sales_resp.status_code == 200
        sales_body = sales_resp.json()
        assert sales_body["totals"]["order_count"] == 1
        assert sales_body["totals"]["gross_sales_incl_vat"] == "19.59"
        assert sales_body["totals"]["refunded_total"] == "4.00"
        assert sales_body["totals"]["net_sales_incl_vat"] == "15.59"

        vat_resp = await client.get(
            f"/api/v1/admin/reports/vat-summary?from={yesterday.isoformat()}&to={today.isoformat()}",
            headers=mgr_headers,
        )
        assert vat_resp.status_code == 200
        vat_body = vat_resp.json()
        assert vat_body["totals"] == {
            "settled_order_count": 1,
            "cancelled_settled_order_count": 0,
            "merchandise_net_incl_vat": "14.00",
            "delivery_fee_incl_vat": "4.99",
            "drs_deposit_total": "0.60",
            "net_excl_vat_total": "16.79",
            "vat_total": "2.80",
            "gross_orders_total": "19.59",
            "refunded_total": "4.00",
            "net_settled_after_refunds": "15.59",
        }
        assert Decimal(vat_body["totals"]["net_excl_vat_total"]) + Decimal(
            vat_body["totals"]["vat_total"]
        ) == Decimal(vat_body["totals"]["gross_orders_total"])

        vat_csv = await client.get(
            f"/api/v1/admin/reports/vat-summary?from={yesterday.isoformat()}&to={today.isoformat()}&format=csv",
            headers=mgr_headers,
        )
        assert vat_csv.status_code == 200
        assert "STANDARD_23,Products · STANDARD_23,0.2300,1,1,8.13,1.87,10.00" in vat_csv.text
        assert "DELIVERY_FEE,Delivery Fees,,1,1,4.06,0.93,4.99" in vat_csv.text
        assert "DRS_DEPOSIT,Re-turn DRS Deposits (0% VAT),0.0000,1,1,0.60,0.00,0.60" in vat_csv.text
