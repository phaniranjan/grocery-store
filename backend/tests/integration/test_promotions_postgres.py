import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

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
    """Reset and upgrade PostgreSQL 16 schema cleanly for promotion integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_promotions_lifecycle_largest_remainder_and_redemption_limits_in_postgres(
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
        pw_hash = PasswordHasher().hash_password("ManagerPromoPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'manager-promo@grocerystore.ie', :pw, :role, TRUE)"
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

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager-promo@grocerystore.ie", "password": "ManagerPromoPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        # Confirm VAT settings (note: PATCH /admin/settings requires ADMIN, so set via SQL)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, delivery_vat_mode, vat_rounding_mode, tax_config_confirmed) "
                    "VALUES (1, 'Grocery Store', 'STANDARD_23', 'LINE_LEVEL', TRUE) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "delivery_vat_mode = 'STANDARD_23', "
                    "vat_rounding_mode = 'LINE_LEVEL', "
                    "tax_config_confirmed = TRUE"
                )
            )

        cat_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Promotion Test Goods"},
            headers=mgr_headers,
        )
        assert cat_resp.status_code == 201
        cat_id = cat_resp.json()["id"]

        product_ids: list[UUID] = []
        for idx, (sku, tax_id, drs) in enumerate(
            [
                ("PRM-ITEM-1", str(std_tax_id), "1.50"),
                ("PRM-ITEM-2", str(zero_tax_id), "0.00"),
                ("PRM-ITEM-3", str(zero_tax_id), "0.00"),
            ],
            start=1,
        ):
            prod_resp = await client.post(
                "/api/v1/admin/products",
                json={
                    "category_id": cat_id,
                    "tax_category_id": tax_id,
                    "sku": sku,
                    "name": f"Promo Test Product {idx}",
                    "pricing_unit": "UNIT",
                    "unit_display_label": "1 pack",
                    "unit_price_incl_vat": "10.00",
                    "deposit_amount_eur": drs,
                    "initial_stock_qty": "10",
                },
                headers=mgr_headers,
            )
            assert prod_resp.status_code == 201
            product_ids.append(UUID(prod_resp.json()["id"]))

        # Create promo with EUR 30.00 minimum merchandise spend (excluding DRS)
        promo_resp = await client.post(
            "/api/v1/admin/promotions",
            json={
                "code": "ireland1",
                "discount_type": "FIXED_AMOUNT",
                "discount_value": "1.00",
                "min_order_eur": "30.00",
                "max_uses_per_customer": 1,
                "starts_at": (now - timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(days=7)).isoformat(),
            },
            headers=mgr_headers,
        )
        assert promo_resp.status_code == 201
        promo_id = UUID(promo_resp.json()["id"])
        assert promo_resp.json()["code"] == "IRELAND1"

        list_resp = await client.get("/api/v1/admin/promotions", headers=mgr_headers)
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1

        # Update promo and confirm audit logs recorded
        patch_resp = await client.patch(
            f"/api/v1/admin/promotions/{promo_id}",
            json={"max_total_uses": 50},
            headers=mgr_headers,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["max_total_uses"] == 50

        async with engine.connect() as conn:
            audit_rows = (
                await conn.execute(
                    text(
                        "SELECT action FROM audit_logs WHERE entity_type = 'promotion' "
                        "AND entity_id = :eid ORDER BY created_at ASC"
                    ),
                    {"eid": promo_id},
                )
            ).fetchall()
            assert [row[0] for row in audit_rows] == ["PROMOTION_CREATED", "PROMOTION_UPDATED"]

        # Register customer and populate cart
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "promo-shopper@example.ie",
                "password": "ShopperPromoPass123!",
                "first_name": "Eoin",
                "last_name": "Doyle",
                "phone": "+353871112233",
            },
        )
        assert reg_resp.status_code == 201
        cust_headers = {"Authorization": f"Bearer {reg_resp.json()['access_token']}"}
        me_resp = await client.get("/api/v1/customers/me", headers=cust_headers)
        assert me_resp.status_code == 200
        customer_id = UUID(me_resp.json()["id"])

        for pid in product_ids[:2]:
            add_resp = await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(pid), "quantity": "1"},
                headers=cust_headers,
            )
            assert add_resp.status_code == 200

        # Merchandise is 20.00 (+ 1.50 DRS = 21.50) -> still below min_order_eur 30.00
        rejected = await client.post(
            "/api/v1/cart/promo",
            json={"code": "ireland1"},
            headers=cust_headers,
        )
        assert rejected.status_code == 422
        assert rejected.json()["error"]["code"] == "PROMO_MIN_ORDER_NOT_MET"

        # Add 3rd product -> 30.00 merchandise + 1.50 DRS
        add_third = await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(product_ids[2]), "quantity": "1"},
            headers=cust_headers,
        )
        assert add_third.status_code == 200

        applied = await client.post(
            "/api/v1/cart/promo",
            json={"code": "ireland1"},
            headers=cust_headers,
        )
        assert applied.status_code == 200
        cart = applied.json()
        assert cart["promo_code"] == "IRELAND1"
        assert cart["discount_amount"] == "1.00"
        assert cart["subtotal_incl_vat"] == "30.00"
        assert cart["deposit_total"] == "1.50"
        assert cart["estimated_total_incl_vat"] == "30.50"
        allocs = sorted([item["discount_allocated"] for item in cart["items"]], reverse=True)
        assert allocs == ["0.34", "0.33", "0.33"]

        # Remove promo cleanly
        removed = await client.delete("/api/v1/cart/promo", headers=cust_headers)
        assert removed.status_code == 200
        assert removed.json()["promo_code"] is None
        assert removed.json()["discount_amount"] == "0.00"

        # Seed a completed order + promotion_redemptions record in PostgreSQL to verify limit check
        slot_id = uuid4()
        order_id = uuid4()
        async with engine.begin() as conn:
            slot_start = now + timedelta(days=1)
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders) "
                    "VALUES (:id, 'DELIVERY', :sdate, :starts, :ends, :cutoff, 10)"
                ),
                {
                    "id": slot_id,
                    "sdate": date.today() + timedelta(days=1),
                    "starts": slot_start,
                    "ends": slot_start + timedelta(hours=2),
                    "cutoff": slot_start - timedelta(hours=2),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO orders "
                    "(id, order_number, customer_id, slot_id, promotion_id, fulfilment_type, "
                    "status, subtotal_incl_vat, discount_amount, vat_total, total_amount) "
                    "VALUES (:id, 'ORD-PROMO-1', :cid, :sid, :pid, 'DELIVERY', 'CONFIRMED', "
                    "30.00, 1.00, 1.81, 30.50)"
                ),
                {"id": order_id, "cid": customer_id, "sid": slot_id, "pid": promo_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO promotion_redemptions "
                    "(promotion_id, customer_id, order_id, discount_applied_eur) "
                    "VALUES (:pid, :cid, :oid, 1.00)"
                ),
                {"pid": promo_id, "cid": customer_id, "oid": order_id},
            )

        reapply_blocked = await client.post(
            "/api/v1/cart/promo",
            json={"code": "IRELAND1"},
            headers=cust_headers,
        )
        assert reapply_blocked.status_code == 422
        assert reapply_blocked.json()["error"]["code"] == "PROMO_CUSTOMER_LIMIT_REACHED"

        # Verify 3G.8 active offers discovery (anon vs authenticated customer limit) and admin
        # detail + redemption ledger SQL joins in PostgreSQL
        anon_active = await client.get("/api/v1/promotions/active")
        assert anon_active.status_code == 200
        assert anon_active.json()["total"] == 1
        assert anon_active.json()["items"][0]["customer_redemptions_used"] is None

        cust_active = await client.get("/api/v1/promotions/active", headers=cust_headers)
        assert cust_active.status_code == 200
        active_item = cust_active.json()["items"][0]
        assert active_item["code"] == "IRELAND1"
        assert active_item["customer_redemptions_used"] == 1
        assert active_item["remaining_uses_for_customer"] == 0
        assert active_item["eligible_for_customer"] is False

        detail_resp = await client.get(f"/api/v1/admin/promotions/{promo_id}", headers=mgr_headers)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["promotion"]["lifecycle_status"] == "LIVE"
        assert detail_resp.json()["redemption_count"] == 1
        assert detail_resp.json()["total_discount_granted_eur"] == "1.00"

        redemptions_resp = await client.get(
            f"/api/v1/admin/promotions/{promo_id}/redemptions", headers=mgr_headers
        )
        assert redemptions_resp.status_code == 200
        assert redemptions_resp.json()["total"] == 1
        assert redemptions_resp.json()["items"][0]["order_number"] == "ORD-PROMO-1"
        assert redemptions_resp.json()["items"][0]["customer_email"] == "promo-shopper@example.ie"
        assert redemptions_resp.json()["items"][0]["discount_applied_eur"] == "1.00"

        # Increment current_uses to 1 and confirm max_total_uses cannot be set below current_uses
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE promotions SET current_uses = 2 WHERE id = :pid"),
                {"pid": promo_id},
            )
        bad_limit_resp = await client.patch(
            f"/api/v1/admin/promotions/{promo_id}",
            json={"max_total_uses": 1},
            headers=mgr_headers,
        )
        assert bad_limit_resp.status_code == 422
        assert bad_limit_resp.json()["error"]["code"] == "INVALID_PROMOTION_LIMIT"
