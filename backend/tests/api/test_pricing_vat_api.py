from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLogModel
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.models import ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.dependencies import get_pricing_vat_service
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.pricing_vat.service import PricingVatService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()

    async def __aenter__(self) -> "_FakeUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.users: dict[UUID, UserModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.audit_logs: list[AuditLogModel] = []
        self.now = now


class _MemoryPricingRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_tax_categories(self, *, active_only: bool = False) -> list[TaxCategoryModel]:
        rows = list(self._state.tax_categories.values())
        if active_only:
            rows = [r for r in rows if r.is_active]
        return sorted(rows, key=lambda r: (r.rate, r.code))

    async def get_tax_category_by_id(
        self, tax_category_id: UUID, *, for_update: bool = False
    ) -> TaxCategoryModel | None:
        _ = for_update
        return self._state.tax_categories.get(tax_category_id)

    async def get_tax_category_by_code(
        self, code: str, *, active_only: bool = False
    ) -> TaxCategoryModel | None:
        return next(
            (
                r
                for r in self._state.tax_categories.values()
                if r.code == code and (not active_only or r.is_active)
            ),
            None,
        )

    async def add_tax_category(self, category: TaxCategoryModel) -> TaxCategoryModel:
        self._state.tax_categories[category.id] = category
        return category

    async def get_product_with_inventory_for_update(
        self, product_id: UUID
    ) -> tuple[ProductModel, InventoryItemModel] | None:
        product = self._state.products.get(product_id)
        inventory = self._state.inventory.get(product_id)
        if product is None or inventory is None:
            return None
        return product, inventory

    async def get_store_settings(self, *, for_update: bool = False) -> StoreSettingsModel | None:
        _ = for_update
        return self._state.store_settings

    async def get_or_create_store_settings_for_update(self) -> StoreSettingsModel:
        if self._state.store_settings is None:
            self._state.store_settings = StoreSettingsModel(
                id=1,
                store_name="Grocery Store",
                min_order_eur=Decimal("0.00"),
                delivery_fee_eur=Decimal("0.00"),
                free_delivery_threshold_eur=None,
                collection_fee_eur=Decimal("0.00"),
                delivery_vat_mode=None,
                vat_rounding_mode=None,
                tax_config_confirmed=False,
                tax_confirmed_at=None,
                allowed_eircode_prefixes=[],
                updated_at=self._state.now,
            )
        return self._state.store_settings


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _FakeAuthService:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._state.users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


def _create_test_app(state: _MemoryState) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    service = PricingVatService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        pricing_repo_factory=lambda _session: _MemoryPricingRepo(state),
        audit_repo_factory=lambda _session: _MemoryAuditRepo(state),
        clock=lambda: state.now,
    )
    app.dependency_overrides[get_pricing_vat_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    return app, settings


@pytest.mark.api
async def test_pricing_vat_and_settings_rbac_matrix_and_validation() -> None:
    now = datetime.now(UTC)
    state = _MemoryState(now=now)
    app, settings = _create_test_app(state)

    customer = UserModel(
        id=uuid4(),
        email="customer@grocerystore.ie",
        password_hash="h",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    picker = UserModel(
        id=uuid4(),
        email="picker@grocerystore.ie",
        password_hash="h",
        role=UserRole.PICKER_STAFF.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    manager = UserModel(
        id=uuid4(),
        email="manager@grocerystore.ie",
        password_hash="h",
        role=UserRole.STORE_MANAGER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    admin = UserModel(
        id=uuid4(),
        email="admin@grocerystore.ie",
        password_hash="h",
        role=UserRole.ADMIN.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    for user in (customer, picker, manager, admin):
        state.users[user.id] = user

    zero_tax = TaxCategoryModel(
        id=uuid4(),
        code="ZERO",
        name="Zero Rated Food",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    std_tax = TaxCategoryModel(
        id=uuid4(),
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.tax_categories[zero_tax.id] = zero_tax
    state.tax_categories[std_tax.id] = std_tax

    product = ProductModel(
        id=uuid4(),
        category_id=uuid4(),
        tax_category_id=zero_tax.id,
        sku="WATER-500",
        barcode=None,
        name="Irish Spring Water 500ml",
        slug="irish-spring-water-500ml",
        brand="Glen",
        description=None,
        pricing_unit="UNIT",
        unit_display_label="500ml",
        estimated_weight_grams=None,
        unit_price_incl_vat=Decimal("1.00"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=[],
        image_url=None,
        is_age_restricted=False,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.products[product.id] = product
    state.inventory[product.id] = InventoryItemModel(
        product_id=product.id,
        on_hand_qty=Decimal("15.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
        version=1,
        updated_at=now,
    )

    customer_token = create_access_token(
        subject=str(customer.id), role=UserRole.CUSTOMER, settings=settings, now=now
    )
    picker_token = create_access_token(
        subject=str(picker.id), role=UserRole.PICKER_STAFF, settings=settings, now=now
    )
    manager_token = create_access_token(
        subject=str(manager.id), role=UserRole.STORE_MANAGER, settings=settings, now=now
    )
    admin_token = create_access_token(
        subject=str(admin.id), role=UserRole.ADMIN, settings=settings, now=now
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Anonymous gets 401
        assert (await client.get("/api/v1/admin/tax-categories")).status_code == 401
        assert (await client.get("/api/v1/admin/settings")).status_code == 401

        # Customer & Picker get 403 everywhere
        for token in (customer_token, picker_token):
            headers = {"Authorization": f"Bearer {token}"}
            assert (
                await client.get("/api/v1/admin/tax-categories", headers=headers)
            ).status_code == 403
            assert (await client.get("/api/v1/admin/settings", headers=headers)).status_code == 403
            assert (
                await client.put(
                    f"/api/v1/admin/products/{product.id}/price",
                    json={
                        "unit_price_incl_vat": "1.20",
                        "tax_category_id": str(std_tax.id),
                    },
                    headers=headers,
                )
            ).status_code == 403

        # Store Manager can list tax categories, view settings, and update product pricing + DRS
        mgr_headers = {"Authorization": f"Bearer {manager_token}"}
        tax_list = await client.get("/api/v1/admin/tax-categories", headers=mgr_headers)
        assert tax_list.status_code == 200
        assert [t["code"] for t in tax_list.json()] == ["ZERO", "STANDARD_23"]

        settings_get = await client.get("/api/v1/admin/settings", headers=mgr_headers)
        assert settings_get.status_code == 200
        assert settings_get.json()["tax_config_confirmed"] is False

        price_put = await client.put(
            f"/api/v1/admin/products/{product.id}/price",
            json={
                "unit_price_incl_vat": "1.25",
                "compare_at_price": "1.50",
                "deposit_amount_eur": "0.15",
                "tax_category_id": str(std_tax.id),
            },
            headers=mgr_headers,
        )
        assert price_put.status_code == 200
        body = price_put.json()
        assert body["unit_price_incl_vat"] == "1.25"
        assert body["compare_at_price"] == "1.50"
        assert body["deposit_amount_eur"] == "0.15"
        assert body["tax_category"]["code"] == "STANDARD_23"

        # Store Manager CANNOT mutate tax categories or store settings (ADMIN only)
        assert (
            await client.post(
                "/api/v1/admin/tax-categories",
                json={"code": "REDUCED_13_5", "name": "Reduced", "rate": "0.1350"},
                headers=mgr_headers,
            )
        ).status_code == 403
        assert (
            await client.patch(
                f"/api/v1/admin/tax-categories/{std_tax.id}",
                json={"name": "Standard VAT 23%"},
                headers=mgr_headers,
            )
        ).status_code == 403
        assert (
            await client.patch(
                "/api/v1/admin/settings",
                json={"delivery_fee_eur": "4.50"},
                headers=mgr_headers,
            )
        ).status_code == 403

        # ADMIN can create/patch tax categories and confirm store settings
        adm_headers = {"Authorization": f"Bearer {admin_token}"}
        create_tax = await client.post(
            "/api/v1/admin/tax-categories",
            json={"code": "REDUCED_13_5", "name": "Reduced 13.5%", "rate": "0.1350"},
            headers=adm_headers,
        )
        assert create_tax.status_code == 201
        assert create_tax.json()["rate"] == "0.1350"

        patch_tax = await client.patch(
            f"/api/v1/admin/tax-categories/{create_tax.json()['id']}",
            json={"name": "Irish Reduced 13.5%"},
            headers=adm_headers,
        )
        assert patch_tax.status_code == 200
        assert patch_tax.json()["name"] == "Irish Reduced 13.5%"

        # Reject confirming settings without both VAT modes configured
        bad_confirm = await client.patch(
            "/api/v1/admin/settings",
            json={"tax_config_confirmed": True},
            headers=adm_headers,
        )
        assert bad_confirm.status_code == 422
        assert bad_confirm.json()["error"]["code"] == "INCOMPLETE_TAX_CONFIGURATION"

        good_confirm = await client.patch(
            "/api/v1/admin/settings",
            json={
                "min_order_eur": "25.00",
                "delivery_fee_eur": "4.95",
                "delivery_vat_mode": DeliveryVatMode.PROPORTIONAL.value,
                "vat_rounding_mode": VatRoundingMode.BUCKET_LEVEL.value,
                "tax_config_confirmed": True,
                "allowed_eircode_prefixes": ["D01", "D02"],
            },
            headers=adm_headers,
        )
        assert good_confirm.status_code == 200
        confirmed_json = good_confirm.json()
        assert confirmed_json["tax_config_confirmed"] is True
        assert confirmed_json["tax_confirmed_at"] is not None
        assert confirmed_json["delivery_vat_mode"] == "PROPORTIONAL"
        assert confirmed_json["vat_rounding_mode"] == "BUCKET_LEVEL"
        assert confirmed_json["allowed_eircode_prefixes"] == ["D01", "D02"]

        # Changing a confirmed tax setting while attempting simultaneous confirmation is rejected
        same_req_change = await client.patch(
            "/api/v1/admin/settings",
            json={
                "delivery_vat_mode": DeliveryVatMode.ZERO_OR_EXEMPT.value,
                "tax_config_confirmed": True,
            },
            headers=adm_headers,
        )
        assert same_req_change.status_code == 422
        assert same_req_change.json()["error"]["code"] == "TAX_RECONFIRMATION_REQUIRED"

        # Changing delivery_vat_mode invalidates prior confirmation until explicitly reconfirmed
        invalidate_resp = await client.patch(
            "/api/v1/admin/settings",
            json={"delivery_vat_mode": DeliveryVatMode.ZERO_OR_EXEMPT.value},
            headers=adm_headers,
        )
        assert invalidate_resp.status_code == 200
        assert invalidate_resp.json()["delivery_vat_mode"] == "ZERO_OR_EXEMPT"
        assert invalidate_resp.json()["tax_config_confirmed"] is False
        assert invalidate_resp.json()["tax_confirmed_at"] is None

        reconfirm_resp = await client.patch(
            "/api/v1/admin/settings",
            json={"tax_config_confirmed": True},
            headers=adm_headers,
        )
        assert reconfirm_resp.status_code == 200
        assert reconfirm_resp.json()["tax_config_confirmed"] is True
        assert reconfirm_resp.json()["tax_confirmed_at"] is not None
