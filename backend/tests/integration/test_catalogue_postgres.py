import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import PasswordHasher, UserRole
from app.main import create_app
from app.modules.auth.models import UserModel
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
    """Reset and upgrade PostgreSQL 16 schema cleanly for catalogue integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_categories_and_catalogue_postgres_search_hierarchy_and_constraints(
    migrated_db: Settings,
    tmp_path: Path,
) -> None:
    app = create_app(migrated_db.model_copy(update={"media_local_root": str(tmp_path)}))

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
        pw_hash = PasswordHasher().hash_password("ManagerPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'manager@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": manager_id, "pw": pw_hash, "role": UserRole.STORE_MANAGER.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:z_id, 'ZERO', 'Zero Rated Food', 0.0000, TRUE), "
                    "(:s_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE)"
                ),
                {"z_id": zero_tax_id, "s_id": std_tax_id},
            )

        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager@grocerystore.ie", "password": "ManagerPass123!"},
        )
        assert login_resp.status_code == 200
        headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

        # Create 2-level category hierarchy
        dept = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Dairy & Chilled", "sort_order": 1},
            headers=headers,
        )
        assert dept.status_code == 201
        dept_id = dept.json()["id"]

        butter_cat = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Butter & Spreads", "parent_id": dept_id, "sort_order": 1},
            headers=headers,
        )
        assert butter_cat.status_code == 201
        butter_cat_id = butter_cat.json()["id"]

        # 3rd-level category rejected
        grandchild = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Salted Butter", "parent_id": butter_cat_id},
            headers=headers,
        )
        assert grandchild.status_code == 422

        # Duplicate slug rejected with 409
        dup_cat = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Butter & Spreads"},
            headers=headers,
        )
        assert dup_cat.status_code == 409

        # Public category tree endpoint serializes 2-level hierarchy cleanly after UoW exit
        tree_resp = await client.get("/api/v1/categories")
        assert tree_resp.status_code == 200
        tree_payload = tree_resp.json()
        assert len(tree_payload) == 1
        assert tree_payload[0]["id"] == dept_id
        assert tree_payload[0]["name"] == "Dairy & Chilled"
        assert [child["id"] for child in tree_payload[0]["children"]] == [butter_cat_id]
        assert [child["name"] for child in tree_payload[0]["children"]] == ["Butter & Spreads"]

        # Create products + 1:1 inventory rows
        p1 = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": butter_cat_id,
                "tax_category_id": str(zero_tax_id),
                "sku": "KERRY-250",
                "name": "Kerrygold Pure Irish Butter",
                "brand": "Kerrygold",
                "description": "Grass-fed Irish creamery butter 250g",
                "pricing_unit": "UNIT",
                "unit_display_label": "250g",
                "unit_price_incl_vat": "3.49",
                "dietary_tags": ["VEGETARIAN", "GLUTEN_FREE"],
                "allergens": ["milk"],
                "initial_stock_qty": "25.000",
            },
            headers=headers,
        )
        assert p1.status_code == 201
        p1_id = UUID(p1.json()["id"])

        p2 = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": dept_id,
                "tax_category_id": str(std_tax_id),
                "sku": "SPARK-500",
                "name": "Ballygowan Sparkling Water",
                "brand": "Ballygowan",
                "description": "Natural Irish sparkling mineral water 500ml",
                "pricing_unit": "UNIT",
                "unit_display_label": "500ml",
                "unit_price_incl_vat": "1.20",
                "deposit_amount_eur": "0.15",
                "dietary_tags": ["VEGAN", "GLUTEN_FREE"],
                "initial_stock_qty": "0.000",
            },
            headers=headers,
        )
        assert p2.status_code == 201
        p2_id = UUID(p2.json()["id"])

        # Duplicate SKU conflict
        dup_sku = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": dept_id,
                "tax_category_id": str(zero_tax_id),
                "sku": "KERRY-250",
                "name": "Another Butter",
                "pricing_unit": "UNIT",
                "unit_display_label": "250g",
                "unit_price_incl_vat": "2.99",
            },
            headers=headers,
        )
        assert dup_sku.status_code == 409

        # Parent category filter returns both parent and child products
        dept_products = await client.get("/api/v1/products", params={"category_id": dept_id})
        assert dept_products.status_code == 200
        assert dept_products.json()["total"] == 2

        # in_stock_only filters out zero-stock product
        in_stock = await client.get("/api/v1/products", params={"in_stock_only": "true"})
        assert in_stock.status_code == 200
        assert [item["id"] for item in in_stock.json()["items"]] == [str(p1_id)]

        # PostgreSQL pg_trgm fuzzy search tolerates typos ("Kerrygld")
        fuzzy = await client.get("/api/v1/products", params={"q": "Kerrygld"})
        assert fuzzy.status_code == 200
        assert fuzzy.json()["total"] == 1
        assert fuzzy.json()["items"][0]["id"] == str(p1_id)

        # Full-text English stem/word search matches description ("creamery")
        fts = await client.get("/api/v1/products", params={"q": "creamery"})
        assert fts.status_code == 200
        assert fts.json()["items"][0]["id"] == str(p1_id)

        # Cannot delete category while products reference it
        del_cat = await client.delete(
            f"/api/v1/admin/categories/{butter_cat_id}",
            headers=headers,
        )
        assert del_cat.status_code == 409

        # Soft-deactivate p2 and verify DB rows & audit logs
        deact = await client.patch(
            f"/api/v1/admin/products/{p2_id}",
            json={"is_active": False},
            headers=headers,
        )
        assert deact.status_code == 200
        assert (await client.get(f"/api/v1/products/{p2_id}")).status_code == 404

        admin_hidden = await client.get(
            "/api/v1/admin/products",
            params={"is_active": "false"},
            headers=headers,
        )
        assert admin_hidden.status_code == 200
        assert admin_hidden.json()["total"] == 1

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        up_resp = await client.post(
            f"/api/v1/admin/products/{p1_id}/image",
            files={"file": ("butter.png", png_bytes, "image/png")},
            headers=headers,
        )
        assert up_resp.status_code == 200
        uploaded_url = up_resp.json()["image_url"]
        assert uploaded_url.startswith(f"/api/media/products/{p1_id}/")
        media_key = uploaded_url.removeprefix("/api/media/")
        assert (await client.get(f"/api/v1/media/{media_key}")).status_code == 200

        async with engine.connect() as conn:
            inv_count = await conn.scalar(text("SELECT COUNT(*) FROM inventory_items"))
            media_count = await conn.scalar(text("SELECT COUNT(*) FROM catalogue_media_assets"))
            audit_count = await conn.scalar(text("SELECT COUNT(*) FROM audit_logs"))
            assert inv_count == 2
            assert media_count == 1
            assert audit_count is not None and audit_count >= 6
            _ = UserModel

        del_img_resp = await client.delete(
            f"/api/v1/admin/products/{p1_id}/image",
            headers=headers,
        )
        assert del_img_resp.status_code == 200
        assert del_img_resp.json()["image_url"] is None
        assert (await client.get(f"/api/v1/media/{media_key}")).status_code == 404


@pytest.mark.integration
async def test_seed_local_database_populates_backfills_and_preserves_custom_image_urls(
    migrated_db: Settings,
) -> None:
    from scripts.seed_local_dev import SEED_PRODUCTS, seed_local_database

    local_settings = migrated_db.model_copy(update={"app_env": "local"})
    summary = await seed_local_database(local_settings, refresh_catalogue=False)
    assert summary["products_seeded"] == len(SEED_PRODUCTS)

    app = create_app(local_settings)
    async with app.router.lifespan_context(app):
        engine = app.state.db_engine
        async with engine.begin() as conn:
            rows = (
                await conn.execute(text("SELECT sku, image_url FROM products ORDER BY sku"))
            ).all()
            expected_by_sku = {item.sku: item.image_url for item in SEED_PRODUCTS}
            assert dict(rows) == expected_by_sku

            # Clear one product's image_url to NULL and set a custom admin URL on another
            await conn.execute(
                text("UPDATE products SET image_url = NULL WHERE sku = 'IE-DAIRY-001'")
            )
            await conn.execute(
                text(
                    "UPDATE products "
                    "SET image_url = '/images/products/custom-admin-eggs.webp', name = 'Old Name' "
                    "WHERE sku = 'IE-DAIRY-002'"
                )
            )

        # Normal re-seed backfills NULL image_url while leaving custom admin URL untouched
        await seed_local_database(local_settings, refresh_catalogue=False)
        async with engine.connect() as conn:
            milk_img = await conn.scalar(
                text("SELECT image_url FROM products WHERE sku = 'IE-DAIRY-001'")
            )
            eggs_row = (
                await conn.execute(
                    text("SELECT name, image_url FROM products WHERE sku = 'IE-DAIRY-002'")
                )
            ).one()
            assert milk_img == "/images/products/organic-irish-whole-milk-2l.webp"
            assert eggs_row.image_url == "/images/products/custom-admin-eggs.webp"
            assert eggs_row.name == "Old Name"

        # --refresh-catalogue updates copy (name) while STILL preserving custom admin image_url
        await seed_local_database(local_settings, refresh_catalogue=True)
        async with engine.connect() as conn:
            eggs_refreshed = (
                await conn.execute(
                    text("SELECT name, image_url FROM products WHERE sku = 'IE-DAIRY-002'")
                )
            ).one()
            assert eggs_refreshed.name == "Free-Range Large Eggs (6 Pack)"
            assert eggs_refreshed.image_url == "/images/products/custom-admin-eggs.webp"
