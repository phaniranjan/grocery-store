import subprocess
import sys
from collections.abc import AsyncIterator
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
    """Reset and upgrade PostgreSQL 16 schema cleanly for cart integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_cart_persistence_price_snapshots_and_merge_in_postgres(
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
        admin_id = uuid4()
        zero_tax_id = uuid4()
        std_tax_id = uuid4()
        pw_hash = PasswordHasher().hash_password("AdminCartPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'admin-cart@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": admin_id, "pw": pw_hash, "role": UserRole.ADMIN.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:z_id, 'ZERO_0', 'Zero Rated Food', 0.0000, TRUE), "
                    "(:s_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE)"
                ),
                {"z_id": zero_tax_id, "s_id": std_tax_id},
            )

        admin_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "admin-cart@grocerystore.ie", "password": "AdminCartPass123!"},
        )
        assert admin_login.status_code == 200
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

        # Confirm store VAT configuration
        settings_resp = await client.put(
            "/api/v1/admin/store-settings",
            json={
                "delivery_vat_mode": "STANDARD_23",
                "vat_rounding_mode": "LINE_LEVEL",
                "confirm_tax_config": True,
            },
            headers=admin_headers,
        )
        assert settings_resp.status_code == 200

        cat_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Cart Fresh Produce"},
            headers=admin_headers,
        )
        assert cat_resp.status_code == 201
        cat_id = cat_resp.json()["id"]

        apples_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(zero_tax_id),
                "sku": "CRT-APL-1",
                "name": "Armagh Bramley Apples",
                "pricing_unit": "KG",
                "unit_display_label": "1 kg",
                "estimated_weight_grams": 1000,
                "unit_price_incl_vat": "2.40",
                "deposit_amount_eur": "0.00",
                "initial_stock_qty": "6.000",
            },
            headers=admin_headers,
        )
        assert apples_resp.status_code == 201
        apples_id = UUID(apples_resp.json()["id"])

        soda_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(std_tax_id),
                "sku": "CRT-SOD-1",
                "name": "Irish Ginger Beer",
                "pricing_unit": "UNIT",
                "unit_display_label": "330ml can",
                "unit_price_incl_vat": "1.23",
                "deposit_amount_eur": "0.15",
                "initial_stock_qty": "4",
            },
            headers=admin_headers,
        )
        assert soda_resp.status_code == 201
        soda_id = UUID(soda_resp.json()["id"])

        # Register customer
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "cart-shopper@example.ie",
                "password": "ShopperPass123!",
                "first_name": "Niamh",
                "last_name": "Kelly",
                "phone": "+353871234560",
                "default_substitution_pref": "REFUND",
            },
        )
        assert reg_resp.status_code == 201
        cust_headers = {"Authorization": f"Bearer {reg_resp.json()['access_token']}"}

        # Add apples and soda
        add_apples = await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(apples_id), "quantity": "1.500"},
            headers=cust_headers,
        )
        assert add_apples.status_code == 200
        assert add_apples.json()["items"][0]["unit_price_snapshot_eur"] == "2.40"
        assert add_apples.json()["items"][0]["substitution_pref"] == "REFUND"

        merge_resp = await client.post(
            "/api/v1/cart/merge",
            json={"items": [{"product_id": str(soda_id), "quantity": "3"}]},
            headers=cust_headers,
        )
        assert merge_resp.status_code == 200
        merged_cart = merge_resp.json()["cart"]
        assert merged_cart["subtotal_incl_vat"] == "7.29"  # 3.60 + 3.69
        assert merged_cart["deposit_total"] == "0.45"  # 3 * 0.15
        assert merged_cart["vat_total"] == "0.69"  # 3 * 0.23
        assert merged_cart["estimated_total_incl_vat"] == "7.74"

        # Reject fractional quantity for UNIT item
        bad_unit = await client.patch(
            f"/api/v1/cart/items/{soda_id}",
            json={"quantity": "1.250"},
            headers=cust_headers,
        )
        assert bad_unit.status_code == 422
        assert bad_unit.json()["error"]["code"] == "INVALID_QUANTITY"

        # Update price and reduce stock on backend; GET /cart surfaces flags + live totals
        price_upd = await client.put(
            f"/api/v1/admin/products/{apples_id}/price",
            json={
                "unit_price_incl_vat": "3.00",
                "tax_category_id": str(zero_tax_id),
                "deposit_amount_eur": "0.00",
            },
            headers=admin_headers,
        )
        assert price_upd.status_code == 200

        stock_adj = await client.post(
            f"/api/v1/admin/inventory/{soda_id}/adjust",
            json={"delta_qty": "-2", "reason": "DAMAGE", "note": "Damaged cans"},
            headers=admin_headers,
        )
        assert stock_adj.status_code == 200

        hydrated = await client.get("/api/v1/cart", headers=cust_headers)
        assert hydrated.status_code == 200
        cart_json = hydrated.json()
        assert cart_json["has_warnings"] is True
        assert cart_json["has_price_changes"] is True
        assert cart_json["has_stock_issues"] is True
        assert cart_json["subtotal_incl_vat"] == "8.19"  # 1.5*3.00 (4.50) + 3.69

        items_by_id = {item["product_id"]: item for item in cart_json["items"]}
        assert items_by_id[str(apples_id)]["unit_price_snapshot_eur"] == "2.40"
        assert items_by_id[str(apples_id)]["unit_price_incl_vat"] == "3.00"
        assert items_by_id[str(apples_id)]["unit_price_delta_eur"] == "0.60"
        assert items_by_id[str(apples_id)]["price_changed"] is True

        assert items_by_id[str(soda_id)]["available_qty"] == "2.000"
        assert items_by_id[str(soda_id)]["insufficient_stock"] is True

        # Clear cart leaves persisted cart empty
        cleared = await client.delete("/api/v1/cart", headers=cust_headers)
        assert cleared.status_code == 200
        assert cleared.json()["item_count"] == 0
        assert cleared.json()["estimated_total_incl_vat"] == "0.00"
