import subprocess
import sys
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import TaxConfigurationUnconfirmedError
from app.core.security import PasswordHasher, UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.pricing_vat.calculator import PricableLineInput
from app.modules.pricing_vat.service import PricingVatService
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
    """Reset and upgrade PostgreSQL 16 schema cleanly for pricing/VAT integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_pricing_vat_drs_and_configurable_tax_settings_postgres(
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
        session_factory = app.state.session_factory
        admin_id = uuid4()
        manager_id = uuid4()
        pw_hash = PasswordHasher().hash_password("StrongPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) VALUES "
                    "(:a_id, 'admin@grocerystore.ie', :pw, :a_role, TRUE), "
                    "(:m_id, 'manager@grocerystore.ie', :pw, :m_role, TRUE)"
                ),
                {
                    "a_id": admin_id,
                    "a_role": UserRole.ADMIN.value,
                    "m_id": manager_id,
                    "m_role": UserRole.STORE_MANAGER.value,
                    "pw": pw_hash,
                },
            )

        admin_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "admin@grocerystore.ie", "password": "StrongPass123!"},
        )
        assert admin_login.status_code == 200
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

        manager_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager@grocerystore.ie", "password": "StrongPass123!"},
        )
        assert manager_login.status_code == 200
        manager_headers = {"Authorization": f"Bearer {manager_login.json()['access_token']}"}

        # Admin configures DB tax categories (no hardcoded rates)
        zero_resp = await client.post(
            "/api/v1/admin/tax-categories",
            json={"code": "ZERO", "name": "Zero Rated Food", "rate": "0.0000"},
            headers=admin_headers,
        )
        assert zero_resp.status_code == 201
        zero_id = zero_resp.json()["id"]

        std_resp = await client.post(
            "/api/v1/admin/tax-categories",
            json={"code": "STANDARD_23", "name": "Standard 23%", "rate": "0.2300"},
            headers=admin_headers,
        )
        assert std_resp.status_code == 201
        std_id = std_resp.json()["id"]

        # Create category and product with 0.00 initial DRS deposit
        cat_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Soft Drinks"},
            headers=manager_headers,
        )
        assert cat_resp.status_code == 201

        prod_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_resp.json()["id"],
                "tax_category_id": zero_id,
                "sku": "SPARK-500",
                "name": "Sparkling Water 500ml",
                "unit_display_label": "500ml",
                "unit_price_incl_vat": "1.20",
                "deposit_amount_eur": "0.00",
                "initial_stock_qty": "30.000",
            },
            headers=manager_headers,
        )
        assert prod_resp.status_code == 201
        product_id = UUID(prod_resp.json()["id"])

        # Manager updates price, DRS deposit (0.15/unit), and VAT category; audit log captured
        put_price = await client.put(
            f"/api/v1/admin/products/{product_id}/price",
            json={
                "unit_price_incl_vat": "1.50",
                "compare_at_price": "1.75",
                "deposit_amount_eur": "0.15",
                "tax_category_id": std_id,
            },
            headers=manager_headers,
        )
        assert put_price.status_code == 200
        assert put_price.json()["unit_price_incl_vat"] == "1.50"
        assert put_price.json()["deposit_amount_eur"] == "0.15"
        assert put_price.json()["tax_category"]["code"] == "STANDARD_23"

        # Before confirmation, store settings are unconfirmed and quote_basket fails closed
        settings_before = await client.get("/api/v1/admin/settings", headers=manager_headers)
        assert settings_before.status_code == 200
        assert settings_before.json()["tax_config_confirmed"] is False

        pricing_service = PricingVatService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory)
        )
        with pytest.raises(TaxConfigurationUnconfirmedError):
            await pricing_service.quote_basket(
                [
                    PricableLineInput(
                        product_id=product_id,
                        ordered_qty=Decimal("4"),
                        unit_price_incl_vat=Decimal("1.50"),
                        deposit_amount_eur=Decimal("0.15"),
                        tax_category_code="STANDARD_23",
                        vat_rate=Decimal("0.2300"),
                    )
                ]
            )

        # Admin confirms tax settings in PostgreSQL (enforces DB CHECK tax_confirmed)
        confirm_resp = await client.patch(
            "/api/v1/admin/settings",
            json={
                "store_name": "Dublin Fresh Market",
                "min_order_eur": "15.00",
                "delivery_fee_eur": "4.99",
                "delivery_vat_mode": "STANDARD_23",
                "vat_rounding_mode": "BUCKET_LEVEL",
                "tax_config_confirmed": True,
                "allowed_eircode_prefixes": ["D01", "D02"],
            },
            headers=admin_headers,
        )
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["tax_config_confirmed"] is True
        assert confirm_resp.json()["tax_confirmed_at"] is not None

        # Confirmed quote succeeds against real PostgreSQL state
        quote = await pricing_service.quote_basket(
            [
                PricableLineInput(
                    product_id=product_id,
                    ordered_qty=Decimal("4"),
                    unit_price_incl_vat=Decimal("1.50"),
                    deposit_amount_eur=Decimal("0.15"),
                    tax_category_code="STANDARD_23",
                    vat_rate=Decimal("0.2300"),
                )
            ],
            discount_amount=Decimal("1.00"),
        )
        # 4 * 1.50 = 6.00; -1.00 = 5.00 @ 23% -> vat 0.93; DRS = 0.60; delivery 4.99 -> vat 0.93
        assert quote.subtotal_incl_vat == Decimal("6.00")
        assert quote.discount_amount == Decimal("1.00")
        assert quote.deposit_total == Decimal("0.60")
        assert quote.delivery_fee_incl_vat == Decimal("4.99")
        assert quote.delivery_fee_vat == Decimal("0.93")
        assert quote.vat_total == Decimal("1.86")
        assert quote.total_amount == Decimal("10.59")

        # Updating vat_rounding_mode invalidates confirmation and blocks pricing until reconfirmed
        change_rounding = await client.patch(
            "/api/v1/admin/settings",
            json={"vat_rounding_mode": "LINE_LEVEL"},
            headers=admin_headers,
        )
        assert change_rounding.status_code == 200
        assert change_rounding.json()["vat_rounding_mode"] == "LINE_LEVEL"
        assert change_rounding.json()["tax_config_confirmed"] is False
        assert change_rounding.json()["tax_confirmed_at"] is None

        with pytest.raises(TaxConfigurationUnconfirmedError):
            await pricing_service.quote_basket(
                [
                    PricableLineInput(
                        product_id=product_id,
                        ordered_qty=Decimal("2"),
                        unit_price_incl_vat=Decimal("1.50"),
                        deposit_amount_eur=Decimal("0.15"),
                        tax_category_code="STANDARD_23",
                        vat_rate=Decimal("0.2300"),
                    )
                ]
            )

        reconfirm = await client.patch(
            "/api/v1/admin/settings",
            json={"tax_config_confirmed": True},
            headers=admin_headers,
        )
        assert reconfirm.status_code == 200
        assert reconfirm.json()["tax_config_confirmed"] is True
        assert reconfirm.json()["tax_confirmed_at"] is not None

        async with engine.connect() as conn:
            audit_rows = (
                await conn.execute(
                    text(
                        "SELECT action, entity_type FROM audit_logs "
                        "WHERE action IN ("
                        "'TAX_CATEGORY_CREATED', 'PRODUCT_PRICE_UPDATED', 'STORE_SETTINGS_UPDATED'"
                        ")"
                    )
                )
            ).all()
        actions = {row[0] for row in audit_rows}
        assert {
            "TAX_CATEGORY_CREATED",
            "PRODUCT_PRICE_UPDATED",
            "STORE_SETTINGS_UPDATED",
        } <= actions
