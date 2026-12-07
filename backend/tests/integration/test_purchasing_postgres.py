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
    """Reset and upgrade PostgreSQL 16 schema cleanly for purchasing integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_purchasing_lifecycle_idempotency_concurrency_and_short_closure_postgres(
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
        mgr_id = uuid4()
        picker_id = uuid4()
        cat_id = uuid4()
        tax_id = uuid4()
        prod_id = uuid4()
        pw_hash = PasswordHasher().hash_password("PurchPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) VALUES "
                    "(:m_id, 'mgr-po@grocerystore.ie', :pw, :m_role, TRUE), "
                    "(:p_id, 'pick-po@grocerystore.ie', :pw, :p_role, TRUE)"
                ),
                {
                    "m_id": mgr_id,
                    "m_role": UserRole.STORE_MANAGER.value,
                    "p_id": picker_id,
                    "p_role": UserRole.PICKER_STAFF.value,
                    "pw": pw_hash,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:cid, 'Bakery', 'bakery', 1, TRUE)"
                ),
                {"cid": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:tid, 'ZERO_0', 'Zero 0%', 0.0000, TRUE)"
                ),
                {"tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products (id, category_id, tax_category_id, sku, name, slug, "
                    "pricing_unit, unit_display_label, unit_price_incl_vat, is_active) VALUES "
                    "(:pid, :cid, :tid, 'BREAD-01', 'Sourdough Loaf 800g', 'sourdough-loaf', "
                    "'UNIT', '800g', 4.20, TRUE)"
                ),
                {"pid": prod_id, "cid": cat_id, "tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items (product_id, on_hand_qty, reserved_qty, "
                    "low_stock_threshold) VALUES (:pid, 10.000, 2.000, 108.000)"
                ),
                {"pid": prod_id},
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "mgr-po@grocerystore.ie", "password": "PurchPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_h = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        picker_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "pick-po@grocerystore.ie", "password": "PurchPass123!"},
        )
        assert picker_login.status_code == 200
        picker_h = {"Authorization": f"Bearer {picker_login.json()['access_token']}"}

        # PICKER_STAFF denied across suppliers & POs
        assert (await client.get("/api/v1/admin/suppliers", headers=picker_h)).status_code == 403
        assert (
            await client.get("/api/v1/admin/purchase-orders", headers=picker_h)
        ).status_code == 403

        # 1. Create supplier + map product at 2.15 EUR
        sup_resp = await client.post(
            "/api/v1/admin/suppliers",
            headers=mgr_h,
            json={"code": "SUP-BAK", "name": "Dublin Artisan Bakery", "lead_time_days": 1},
        )
        assert sup_resp.status_code == 201
        sup_id = sup_resp.json()["id"]

        map_resp = await client.put(
            f"/api/v1/admin/suppliers/{sup_id}/products",
            headers=mgr_h,
            json={
                "product_id": str(prod_id),
                "supplier_sku": "DAB-LOAF",
                "unit_cost_excl_vat": "2.15",
                "min_order_qty": "10",
                "is_preferred": True,
            },
        )
        assert map_resp.status_code == 200

        # 2. Generate DRAFT PO from low stock (shortfall = 108 - 8 = 100)
        draft_resp = await client.post(
            "/api/v1/admin/purchase-orders/from-low-stock",
            headers=mgr_h,
            json={"supplier_id": sup_id},
        )
        assert draft_resp.status_code == 201
        po_data = draft_resp.json()
        assert po_data["status"] == "DRAFT"
        assert po_data["items"][0]["ordered_qty"] == "100.000"
        assert po_data["items"][0]["unit_cost_excl_vat_snapshot"] == "2.15"
        po_id = po_data["id"]
        po_item_id = po_data["items"][0]["id"]

        # Change supplier catalog price to 2.90; PO snapshot must stay 2.15
        await client.put(
            f"/api/v1/admin/suppliers/{sup_id}/products",
            headers=mgr_h,
            json={
                "product_id": str(prod_id),
                "supplier_sku": "DAB-LOAF",
                "unit_cost_excl_vat": "2.90",
                "min_order_qty": "10",
            },
        )

        # 3. Submit PO manually
        submit_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/submit",
            headers=mgr_h,
        )
        assert submit_resp.status_code == 200
        assert submit_resp.json()["status"] == "SUBMITTED"
        assert submit_resp.json()["items"][0]["unit_cost_excl_vat_snapshot"] == "2.15"

        # 4. Partial receipt: 70 accepted, 5 damaged, 2 rejected
        r1 = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/receive",
            headers={**mgr_h, "Idempotency-Key": "pg-grn-1"},
            json={
                "notes": "First van drop",
                "items": [
                    {
                        "purchase_order_item_id": po_item_id,
                        "accepted_qty": "70",
                        "damaged_qty": "5",
                        "rejected_qty": "2",
                    }
                ],
            },
        )
        assert r1.status_code == 200
        r1_body = r1.json()
        assert r1_body["replayed"] is False
        assert r1_body["purchase_order"]["status"] == "PARTIALLY_RECEIVED"
        assert r1_body["purchase_order"]["items"][0]["outstanding_qty"] == "30.000"
        receipt_id = UUID(r1_body["receipt"]["id"])

        # Replay with same key must NOT increment stock
        r1_replay = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/receive",
            headers={**mgr_h, "Idempotency-Key": "pg-grn-1"},
            json={
                "notes": "First van drop",
                "items": [
                    {
                        "purchase_order_item_id": po_item_id,
                        "accepted_qty": "70",
                        "damaged_qty": "5",
                        "rejected_qty": "2",
                    }
                ],
            },
        )
        assert r1_replay.status_code == 200
        assert r1_replay.json()["replayed"] is True

        # 5. Concurrent second receipts trying to accept 20 each when only 30 outstanding:
        # row locking guarantees exactly one succeeds (10 remaining) and the other fails with 409
        res_a, res_b = await asyncio.gather(
            client.post(
                f"/api/v1/admin/purchase-orders/{po_id}/receive",
                headers={**mgr_h, "Idempotency-Key": "pg-grn-race-a"},
                json={"items": [{"purchase_order_item_id": po_item_id, "accepted_qty": "20"}]},
            ),
            client.post(
                f"/api/v1/admin/purchase-orders/{po_id}/receive",
                headers={**mgr_h, "Idempotency-Key": "pg-grn-race-b"},
                json={"items": [{"purchase_order_item_id": po_item_id, "accepted_qty": "20"}]},
            ),
        )
        statuses = sorted([res_a.status_code, res_b.status_code])
        assert statuses == [200, 409]

        # 6. Close remaining 10 units short -> RECEIVED, zero extra inventory movements
        close_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/close-short",
            headers=mgr_h,
            json={"reason": "Final 10 loaves oven-failed at bakery"},
        )
        assert close_resp.status_code == 200
        final_po = close_resp.json()
        assert final_po["status"] == "RECEIVED"
        assert final_po["items"][0]["accepted_qty"] == "90.000"
        assert final_po["items"][0]["short_closed_qty"] == "10.000"
        assert final_po["items"][0]["outstanding_qty"] == "0.000"
        assert final_po["closed_short_reason"] == "Final 10 loaves oven-failed at bakery"

        # Verify exact PostgreSQL state: initial 10 + 70 + 20 = 100 on_hand_qty
        async with engine.connect() as conn:
            inv_row = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty FROM inventory_items "
                        "WHERE product_id = :pid"
                    ),
                    {"pid": prod_id},
                )
            ).one()
            assert Decimal(inv_row.on_hand_qty) == Decimal("100.000")
            assert Decimal(inv_row.reserved_qty) == Decimal("2.000")

            movements = (
                await conn.execute(
                    text(
                        "SELECT delta_qty, reason, reference_id, note "
                        "FROM inventory_movements WHERE product_id = :pid ORDER BY created_at ASC"
                    ),
                    {"pid": prod_id},
                )
            ).all()
            assert len(movements) == 2
            assert Decimal(movements[0].delta_qty) == Decimal("70.000")
            assert movements[0].reason == "RESTOCK"
            assert movements[0].reference_id == receipt_id
            assert Decimal(movements[1].delta_qty) == Decimal("20.000")
            assert movements[1].reason == "RESTOCK"

            audit_actions = [
                row[0]
                for row in (
                    await conn.execute(
                        text(
                            "SELECT action FROM audit_logs WHERE entity_id = :po_id "
                            "ORDER BY created_at ASC"
                        ),
                        {"po_id": UUID(po_id)},
                    )
                ).all()
            ]
            assert "PURCHASE_ORDER_DRAFTED_FROM_LOW_STOCK" in audit_actions
            assert "PURCHASE_ORDER_SUBMITTED" in audit_actions
            assert "PURCHASE_ORDER_GOODS_RECEIVED" in audit_actions
            assert "PURCHASE_ORDER_CLOSED_SHORT" in audit_actions
