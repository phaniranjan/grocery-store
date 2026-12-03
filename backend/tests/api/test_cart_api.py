from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.cart.dependencies import get_cart_service
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import HydratedCartRow, ProductBundle
from app.modules.cart.service import CartService
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.customers.models import CustomerProfileModel, SubstitutionPreference
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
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
        self.now = now
        self.users: dict[UUID, UserModel] = {}
        self.profiles: dict[UUID, CustomerProfileModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.carts: dict[UUID, CartModel] = {}
        self.cart_items: dict[tuple[UUID, UUID], CartItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None


class _MemoryCartRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles.get(user_id)

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None:
        _ = for_update
        return self._state.carts.get(customer_id)

    async def get_or_create_cart_for_update(
        self,
        customer_id: UUID,
        *,
        updated_at: datetime,
    ) -> CartModel:
        existing = self._state.carts.get(customer_id)
        if existing is not None:
            return existing
        cart = CartModel(
            id=uuid4(), customer_id=customer_id, promo_code=None, updated_at=updated_at
        )
        self._state.carts[customer_id] = cart
        return cart

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]:
        _ = for_update
        rows: list[HydratedCartRow] = []
        matching = [item for item in self._state.cart_items.values() if item.cart_id == cart_id]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        for item in matching:
            bundle = await self.get_product_bundle(item.product_id)
            if bundle is None:
                continue
            rows.append((item, *bundle))
        return rows

    async def get_cart_item(
        self,
        cart_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartItemModel | None:
        _ = for_update
        return self._state.cart_items.get((cart_id, product_id))

    async def add_cart_item(self, item: CartItemModel) -> CartItemModel:
        if item.id is None:
            item.id = uuid4()
        self._state.cart_items[(item.cart_id, item.product_id)] = item
        return item

    async def delete_cart_item(self, item: CartItemModel) -> None:
        self._state.cart_items.pop((item.cart_id, item.product_id), None)

    async def clear_cart_items(self, cart_id: UUID) -> int:
        keys = [k for k in self._state.cart_items if k[0] == cart_id]
        for key in keys:
            del self._state.cart_items[key]
        return len(keys)

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None:
        product = self._state.products.get(product_id)
        if product is None:
            return None
        category = self._state.categories.get(product.category_id)
        tax_cat = self._state.tax_categories.get(product.tax_category_id)
        inv = self._state.inventory.get(product.id)
        if category is None or tax_cat is None or inv is None:
            return None
        return product, category, tax_cat, inv

    async def get_product_bundles(self, product_ids: Sequence[UUID]) -> dict[UUID, ProductBundle]:
        result: dict[UUID, ProductBundle] = {}
        for pid in product_ids:
            bundle = await self.get_product_bundle(pid)
            if bundle is not None:
                result[pid] = bundle
        return result

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None:
        for cat in self._state.tax_categories.values():
            if cat.code == code and (not active_only or cat.is_active):
                return cat
        return None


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
    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: state.now,
    )
    app.dependency_overrides[get_cart_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    return app, settings


@pytest.mark.api
async def test_cart_api_requires_auth_and_validates_strict_decimal_inputs() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id = uuid4()
    customer_id = uuid4()
    state.users[user_id] = UserModel(
        id=user_id,
        email="shopper@example.ie",
        password_hash="hash",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.profiles[user_id] = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Sean",
        last_name="Murphy",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )

    app, settings = _create_test_app(state)
    token = create_access_token(subject=str(user_id), role=UserRole.CUSTOMER, settings=settings)
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        unauth = await c.get("/api/v1/cart")
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "MISSING_ACCESS_TOKEN"

        float_qty = await c.post(
            "/api/v1/cart/items",
            json={"product_id": str(uuid4()), "quantity": 1.5},
            headers=headers,
        )
        assert float_qty.status_code == 422

        zero_qty = await c.post(
            "/api/v1/cart/items",
            json={"product_id": str(uuid4()), "quantity": "0"},
            headers=headers,
        )
        assert zero_qty.status_code == 422

        empty_patch = await c.patch(
            f"/api/v1/cart/items/{uuid4()}",
            json={},
            headers=headers,
        )
        assert empty_patch.status_code == 422


@pytest.mark.api
async def test_cart_api_crud_merge_and_error_envelopes() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id = uuid4()
    customer_id = uuid4()
    state.users[user_id] = UserModel(
        id=user_id,
        email="shopper@example.ie",
        password_hash="hash",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.profiles[user_id] = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Sean",
        last_name="Murphy",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )

    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id,
        name="Drinks",
        slug="drinks",
        sort_order=1,
        is_active=True,
        created_at=now,
    )
    tax_id = uuid4()
    state.tax_categories[tax_id] = TaxCategoryModel(
        id=tax_id,
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.store_settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Fresh",
        min_order_eur=Decimal("0.00"),
        delivery_fee_eur=Decimal("4.95"),
        collection_fee_eur=Decimal("0.00"),
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
        tax_confirmed_at=now,
        allowed_eircode_prefixes=["D02"],
        updated_at=now,
    )

    cola_id = uuid4()
    state.products[cola_id] = ProductModel(
        id=cola_id,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="DRK-COL-1",
        name="Irish Craft Cola",
        slug="irish-craft-cola",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="330ml can",
        unit_price_incl_vat=Decimal("1.23"),
        deposit_amount_eur=Decimal("0.15"),
        allergens=[],
        dietary_tags=[],
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.inventory[cola_id] = InventoryItemModel(
        product_id=cola_id,
        on_hand_qty=Decimal("5.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("2.000"),
        updated_at=now,
    )

    app, settings = _create_test_app(state)
    token = create_access_token(subject=str(user_id), role=UserRole.CUSTOMER, settings=settings)
    headers = {"Authorization": f"Bearer {token}", "X-Request-ID": "req-cart-api-1"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        add_resp = await c.post(
            "/api/v1/cart/items",
            json={"product_id": str(cola_id), "quantity": "2"},
            headers=headers,
        )
        assert add_resp.status_code == 200
        body = add_resp.json()
        assert body["subtotal_incl_vat"] == "2.46"
        assert body["deposit_total"] == "0.30"
        assert body["vat_total"] == "0.46"
        assert body["estimated_total_incl_vat"] == "2.76"

        # Update quantity beyond stock -> 409 INSUFFICIENT_STOCK envelope
        over_resp = await c.patch(
            f"/api/v1/cart/items/{cola_id}",
            json={"quantity": "6"},
            headers=headers,
        )
        assert over_resp.status_code == 409
        assert over_resp.json()["error"]["code"] == "INSUFFICIENT_STOCK"
        assert over_resp.json()["error"]["request_id"] == "req-cart-api-1"

        # Update valid quantity
        patch_resp = await c.patch(
            f"/api/v1/cart/items/{cola_id}",
            json={"quantity": "3", "substitution_pref": "REFUND"},
            headers=headers,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["items"][0]["quantity"] == "3.000"
        assert patch_resp.json()["items"][0]["substitution_pref"] == "REFUND"

        # Merge exceeding available stock caps at 5
        merge_resp = await c.post(
            "/api/v1/cart/merge",
            json={"items": [{"product_id": str(cola_id), "quantity": "4"}]},
            headers=headers,
        )
        assert merge_resp.status_code == 200
        assert merge_resp.json()["notices"][0]["code"] == "CAPPED_TO_STOCK"
        assert merge_resp.json()["cart"]["items"][0]["quantity"] == "5.000"

        # Delete item
        del_resp = await c.delete(f"/api/v1/cart/items/{cola_id}", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["item_count"] == 0

        missing_del = await c.delete(f"/api/v1/cart/items/{cola_id}", headers=headers)
        assert missing_del.status_code == 404
        assert missing_del.json()["error"]["code"] == "CART_ITEM_NOT_FOUND"

        clear_resp = await c.delete("/api/v1/cart", headers=headers)
        assert clear_resp.status_code == 200
        assert clear_resp.json()["items"] == []
