import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from decimal import Decimal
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
    """Reset and upgrade PostgreSQL 16 schema cleanly for inventory integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_inventory_balances_adjustments_csv_import_and_concurrency_postgres(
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
        manager_id = uuid4()
        picker_id = uuid4()
        tax_id = uuid4()
        pw_hash = PasswordHasher().hash_password("InventoryPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) VALUES "
                    "(:m_id, 'manager@grocerystore.ie', :pw, :m_role, TRUE), "
                    "(:p_id, 'picker@grocerystore.ie', :pw, :p_role, TRUE)"
                ),
                {
                    "m_id": manager_id,
                    "m_role": UserRole.STORE_MANAGER.value,
                    "p_id": picker_id,
                    "p_role": UserRole.PICKER_STAFF.value,
                    "pw": pw_hash,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:t_id, 'ZERO', 'Zero Rated Food', 0.0000, TRUE)"
                ),
                {"t_id": tax_id},
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager@grocerystore.ie", "password": "InventoryPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        picker_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "picker@grocerystore.ie", "password": "InventoryPass123!"},
        )
        assert picker_login.status_code == 200
        picker_headers = {"Authorization": f"Bearer {picker_login.json()['access_token']}"}

        cat = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Fresh Produce"},
            headers=mgr_headers,
        )
        assert cat.status_code == 201
        cat_id = cat.json()["id"]

        p_unit = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(tax_id),
                "sku": "BANANA-BUNCH",
                "name": "Banana Bunch",
                "pricing_unit": "UNIT",
                "unit_display_label": "6 pack",
                "unit_price_incl_vat": "1.60",
                "initial_stock_qty": "4.000",
                "low_stock_threshold": "5.000",
            },
            headers=mgr_headers,
        )
        assert p_unit.status_code == 201
        unit_id = UUID(p_unit.json()["id"])

        p_kg = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(tax_id),
                "sku": "CHEDDAR-KG",
                "name": "Aged Cheddar",
                "pricing_unit": "KG",
                "unit_display_label": "1 kg",
                "estimated_weight_grams": 1000,
                "unit_price_incl_vat": "12.00",
                "initial_stock_qty": "10.000",
                "low_stock_threshold": "2.000",
            },
            headers=mgr_headers,
        )
        assert p_kg.status_code == 201
        kg_id = UUID(p_kg.json()["id"])

        # Simulate active order reservation of 3 units on BANANA-BUNCH
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE inventory_items SET reserved_qty = 3.000 WHERE product_id = :pid"),
                {"pid": unit_id},
            )

        # Picker reads low-stock items (BANANA-BUNCH available = 1.000 <= 5.000)
        low_list = await client.get(
            "/api/v1/admin/inventory?low_stock_only=true",
            headers=picker_headers,
        )
        assert low_list.status_code == 200
        assert low_list.json()["total"] == 1
        assert low_list.json()["items"][0]["sku"] == "BANANA-BUNCH"
        assert low_list.json()["items"][0]["available_qty"] == "1.000"

        # Damage exceeding available stock (reducing on_hand below reserved_qty=3) returns 409
        below_res = await client.post(
            f"/api/v1/admin/inventory/{unit_id}/adjust",
            json={"reason": "DAMAGE", "delta_qty": "-2"},
            headers=mgr_headers,
        )
        assert below_res.status_code == 409
        assert below_res.json()["error"]["code"] == "STOCK_BELOW_RESERVED"

        # Atomic rollback on failed CSV bulk import (row 2 unknown SKU leaves row 1 untouched)
        bad_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "stock.csv",
                    b"sku,counted_qty\nBANANA-BUNCH,20\nNO-SUCH-SKU,5\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert bad_csv.status_code == 404
        assert bad_csv.json()["error"]["code"] == "UNKNOWN_SKU"

        # Verify BANANA-BUNCH remained 4.000 after failed bulk import
        after_fail = await client.get(
            "/api/v1/admin/inventory?q=BANANA",
            headers=mgr_headers,
        )
        assert after_fail.status_code == 200
        assert after_fail.json()["items"][0]["on_hand_qty"] == "4.000"
        assert after_fail.json()["items"][0]["version"] == 1

        # Successful bulk CSV stock-take import across UNIT + KG SKUs
        good_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "stock.csv",
                    b"sku,counted_qty,low_stock_threshold,note\n"
                    b"BANANA-BUNCH,15,4,Morning count\n"
                    b"CHEDDAR-KG,7.500,2.500,Deli count\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert good_csv.status_code == 200
        assert good_csv.json()["processed_count"] == 2
        assert good_csv.json()["adjusted_count"] == 2
        assert good_csv.json()["skipped_count"] == 0

        # Search by SKU, LIKE wildcard escaping, and reason-filtered movement pagination in Postgres
        search_resp = await client.get(
            "/api/v1/admin/inventory?q=%25",
            headers=mgr_headers,
        )
        assert search_resp.status_code == 200
        assert search_resp.json()["total"] == 0

        export_resp = await client.get(
            "/api/v1/admin/inventory/export?q=BANANA",
            headers=mgr_headers,
        )
        assert export_resp.status_code == 200
        assert "BANANA-BUNCH,15.000,4.000,STOCK_TAKE," in export_resp.text

        # Contradictory RESTOCK negative delta CSV rolls back atomically in Postgres
        contradictory_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "contradictory.csv",
                    b"sku,counted_qty,reason\nBANANA-BUNCH,10,RESTOCK\nCHEDDAR-KG,7.500,STOCK_TAKE\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert contradictory_csv.status_code == 422
        assert contradictory_csv.json()["error"]["code"] == "INVALID_CSV_ADJUSTMENT"

        # Mixed adjusted + skipped no-op CSV records movement only for changed SKU
        mixed_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "mixed.csv",
                    b"sku,counted_qty,reason,note\n"
                    b"BANANA-BUNCH,15,STOCK_TAKE,Unchanged\n"
                    b"CHEDDAR-KG,7.500,STOCK_TAKE,Unchanged too\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert mixed_csv.status_code == 200
        assert mixed_csv.json()["adjusted_count"] == 0
        assert mixed_csv.json()["skipped_count"] == 2

        # Concurrent bulk imports in reversed SKU orders serialize cleanly without deadlocks
        bulk_responses = await asyncio.gather(
            client.post(
                "/api/v1/admin/inventory/bulk-import",
                files={
                    "file": (
                        "b1.csv",
                        b"sku,counted_qty,reason\nCHEDDAR-KG,9.000,RESTOCK\nBANANA-BUNCH,18,RESTOCK\n",
                        "text/csv",
                    )
                },
                headers=mgr_headers,
            ),
            client.post(
                "/api/v1/admin/inventory/bulk-import",
                files={
                    "file": (
                        "b2.csv",
                        b"sku,counted_qty,reason\nBANANA-BUNCH,20,RESTOCK\nCHEDDAR-KG,10.500,RESTOCK\n",
                        "text/csv",
                    )
                },
                headers=mgr_headers,
            ),
        )
        assert {resp.status_code for resp in bulk_responses}.issubset({200, 422})

        # Ensure CHEDDAR-KG is back to known 7.500 before concurrent restock assertions
        await client.post(
            f"/api/v1/admin/inventory/{kg_id}/adjust",
            json={"reason": "STOCK_TAKE", "counted_qty": "7.500"},
            headers=mgr_headers,
        )

        # Concurrent restock requests serialize cleanly under PostgreSQL row lock
        responses = await asyncio.gather(
            *[
                client.post(
                    f"/api/v1/admin/inventory/{kg_id}/adjust",
                    json={"reason": "RESTOCK", "delta_qty": "1.250"},
                    headers=mgr_headers,
                )
                for _ in range(5)
            ]
        )
        assert all(resp.status_code == 200 for resp in responses)

        kg_movements = await client.get(
            f"/api/v1/admin/inventory/{kg_id}/movements?reason=RESTOCK&limit=10",
            headers=mgr_headers,
        )
        assert kg_movements.status_code == 200
        assert kg_movements.json()["total"] >= 5

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, version FROM inventory_items WHERE product_id = :pid"
                    ),
                    {"pid": kg_id},
                )
            ).one()
            audit_count = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM audit_logs WHERE action IN "
                        "('INVENTORY_ADJUSTED', 'INVENTORY_BULK_IMPORTED')"
                    )
                )
            ).scalar_one()
        assert row[0] == Decimal("13.750")
        assert row[1] >= 7
        assert audit_count >= 6
