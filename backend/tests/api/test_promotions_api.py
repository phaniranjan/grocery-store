from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.money import ZERO_EUR, quantize_eur
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLogModel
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
from app.modules.promotions.dependencies import get_promotion_service
from app.modules.promotions.models import PromotionModel
from app.modules.promotions.repository import AdminPromotionRedemptionRow
from app.modules.promotions.service import PromotionService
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
        self.promos_by_id: dict[UUID, PromotionModel] = {}
        self.redemptions: dict[tuple[UUID, UUID], int] = {}
        self.redemption_rows: list[AdminPromotionRedemptionRow] = []
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.carts: dict[UUID, CartModel] = {}
        self.cart_items: dict[tuple[UUID, UUID], CartItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.audit_logs: list[AuditLogModel] = []


class _MemoryPromoRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        code_query: str | None = None,
    ) -> list[PromotionModel]:
        rows = list(self._state.promos_by_id.values())
        if is_active is not None:
            rows = [p for p in rows if p.is_active is is_active]
        if code_query:
            needle = code_query.strip().upper()
            rows = [p for p in rows if needle in p.code.upper()]
        return sorted(rows, key=lambda p: (p.starts_at, p.code))

    async def get_promotion_by_id(
        self, promotion_id: UUID, *, for_update: bool = False
    ) -> PromotionModel | None:
        _ = for_update
        return self._state.promos_by_id.get(promotion_id)

    async def get_promotion_by_code(
        self, code: str, *, for_update: bool = False
    ) -> PromotionModel | None:
        _ = for_update
        needle = code.strip().upper()
        for promo in self._state.promos_by_id.values():
            if promo.code.upper() == needle:
                return promo
        return None

    async def add_promotion(self, promotion: PromotionModel) -> PromotionModel:
        if promotion.id is None:
            promotion.id = uuid4()
        self._state.promos_by_id[promotion.id] = promotion
        return promotion

    async def count_customer_redemptions(self, promotion_id: UUID, customer_id: UUID) -> int:
        return self._state.redemptions.get((promotion_id, customer_id), 0)

    async def list_active_promotions(self, *, now: datetime) -> list[PromotionModel]:
        rows = [
            p
            for p in self._state.promos_by_id.values()
            if p.is_active
            and p.starts_at <= now < p.ends_at
            and (p.max_total_uses is None or p.current_uses < p.max_total_uses)
        ]
        return sorted(rows, key=lambda p: (p.ends_at, p.code))

    async def list_customer_redemption_counts(
        self,
        *,
        customer_id: UUID,
        promotion_ids: Sequence[UUID],
    ) -> dict[UUID, int]:
        return {
            pid: self._state.redemptions.get((pid, customer_id), 0)
            for pid in promotion_ids
            if self._state.redemptions.get((pid, customer_id), 0) > 0
        }

    async def get_promotion_redemption_summary(self, promotion_id: UUID) -> tuple[int, Decimal]:
        rows = [r for r in self._state.redemption_rows if r.promotion_id == promotion_id]
        return len(rows), quantize_eur(sum((r.discount_applied_eur for r in rows), ZERO_EUR))

    async def list_promotion_redemptions(
        self,
        promotion_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AdminPromotionRedemptionRow], int, Decimal]:
        rows = sorted(
            [r for r in self._state.redemption_rows if r.promotion_id == promotion_id],
            key=lambda r: r.created_at,
            reverse=True,
        )
        total_discount = quantize_eur(sum((r.discount_applied_eur for r in rows), ZERO_EUR))
        return rows[offset : offset + limit], len(rows), total_discount

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles.get(user_id)

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _MemoryCartRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles.get(user_id)

    async def get_cart_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CartModel | None:
        _ = for_update
        return self._state.carts.get(customer_id)

    async def get_or_create_cart_for_update(
        self, customer_id: UUID, *, updated_at: datetime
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
        self, cart_id: UUID, *, for_update: bool = False
    ) -> list[HydratedCartRow]:
        _ = for_update
        rows: list[HydratedCartRow] = []
        for item in self._state.cart_items.values():
            if item.cart_id != cart_id:
                continue
            product = self._state.products[item.product_id]
            rows.append(
                (
                    item,
                    product,
                    self._state.categories[product.category_id],
                    self._state.tax_categories[product.tax_category_id],
                    self._state.inventory[product.id],
                )
            )
        return sorted(rows, key=lambda r: r[1].sku)

    async def get_cart_item(
        self, cart_id: UUID, product_id: UUID, *, for_update: bool = False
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
        keys = [k for k, v in self._state.cart_items.items() if v.cart_id == cart_id]
        for key in keys:
            self._state.cart_items.pop(key, None)
        return len(keys)

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None:
        product = self._state.products.get(product_id)
        if product is None:
            return None
        return (
            product,
            self._state.categories[product.category_id],
            self._state.tax_categories[product.tax_category_id],
            self._state.inventory[product.id],
        )

    async def get_product_bundles(self, product_ids: Sequence[UUID]) -> dict[UUID, ProductBundle]:
        out: dict[UUID, ProductBundle] = {}
        for pid in product_ids:
            bundle = await self.get_product_bundle(pid)
            if bundle is not None:
                out[pid] = bundle
        return out

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def get_tax_category_by_code(
        self, code: str, *, active_only: bool = True
    ) -> TaxCategoryModel | None:
        return next(
            (
                t
                for t in self._state.tax_categories.values()
                if t.code == code and (not active_only or t.is_active)
            ),
            None,
        )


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
    promo_service = PromotionService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryPromoRepo(state),
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        now_fn=lambda: state.now,
    )
    cart_service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        promo_repo_factory=lambda _s: _MemoryPromoRepo(state),
        clock=lambda: state.now,
    )
    app.dependency_overrides[get_promotion_service] = lambda: promo_service
    app.dependency_overrides[get_cart_service] = lambda: cart_service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    return app, settings


def _auth_headers(settings: Settings, user: UserModel) -> dict[str, str]:
    token = create_access_token(
        subject=str(user.id),
        role=UserRole(user.role),
        settings=settings,
    )
    return {"Authorization": f"Bearer {token}"}


def _seed_users_and_catalogue(
    state: _MemoryState,
) -> tuple[UserModel, UserModel, UserModel, list[UUID]]:
    manager = UserModel(
        id=uuid4(),
        email="manager@grocerystore.ie",
        password_hash="hashed",
        role=UserRole.STORE_MANAGER.value,
        is_active=True,
        created_at=state.now,
    )
    staff = UserModel(
        id=uuid4(),
        email="staff@grocerystore.ie",
        password_hash="hashed",
        role=UserRole.PICKER_STAFF.value,
        is_active=True,
        created_at=state.now,
    )
    customer = UserModel(
        id=uuid4(),
        email="shopper@grocerystore.ie",
        password_hash="hashed",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=state.now,
    )
    state.users[manager.id] = manager
    state.users[staff.id] = staff
    state.users[customer.id] = customer
    state.profiles[customer.id] = CustomerProfileModel(
        id=uuid4(),
        user_id=customer.id,
        first_name="Ciara",
        last_name="Ryan",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
    )

    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id,
        name="Bakery & Drinks",
        slug="bakery-drinks",
        sort_order=1,
        is_active=True,
    )
    std_tax = uuid4()
    zero_tax = uuid4()
    state.tax_categories[std_tax] = TaxCategoryModel(
        id=std_tax,
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.tax_categories[zero_tax] = TaxCategoryModel(
        id=zero_tax,
        code="ZERO_0",
        name="Zero Food",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    state.store_settings = StoreSettingsModel(
        id=1,
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
    )

    product_ids: list[UUID] = []
    for idx in range(3):
        pid = uuid4()
        is_drink = idx == 0
        state.products[pid] = ProductModel(
            id=pid,
            category_id=cat_id,
            tax_category_id=std_tax if is_drink else zero_tax,
            sku=f"SKU-{idx + 1}",
            name=f"Item {idx + 1}",
            slug=f"item-{idx + 1}",
            unit_price_incl_vat=Decimal("10.00"),
            deposit_amount_eur=Decimal("0.50") if is_drink else Decimal("0.00"),
            pricing_unit=PricingUnit.UNIT.value,
            unit_display_label="1 pack",
            is_active=True,
        )
        state.inventory[pid] = InventoryItemModel(
            product_id=pid,
            on_hand_qty=Decimal("20.000"),
            reserved_qty=Decimal("0.000"),
            low_stock_threshold=Decimal("5.000"),
        )
        product_ids.append(pid)

    return manager, staff, customer, product_ids


@pytest.mark.api
async def test_promotions_admin_rbac_and_lifecycle() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    manager, staff, customer, _product_ids = _seed_users_and_catalogue(state)
    app, settings = _create_test_app(state)

    mgr_headers = _auth_headers(settings, manager)
    staff_headers = _auth_headers(settings, staff)
    cust_headers = _auth_headers(settings, customer)

    payload = {
        "code": "save1eur",
        "discount_type": "FIXED_AMOUNT",
        "discount_value": "1.00",
        "min_order_eur": "25.00",
        "max_uses_per_customer": 1,
        "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(days=3)).isoformat(),
    }

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        assert (await client.get("/api/v1/admin/promotions")).status_code == 401
        assert (
            await client.post("/api/v1/admin/promotions", json=payload, headers=cust_headers)
        ).status_code == 403
        assert (
            await client.post("/api/v1/admin/promotions", json=payload, headers=staff_headers)
        ).status_code == 403

        create_resp = await client.post(
            "/api/v1/admin/promotions", json=payload, headers=mgr_headers
        )
        assert create_resp.status_code == 201
        promo_id = create_resp.json()["id"]
        assert create_resp.json()["code"] == "SAVE1EUR"

        dup_resp = await client.post("/api/v1/admin/promotions", json=payload, headers=mgr_headers)
        assert dup_resp.status_code == 409
        assert dup_resp.json()["error"]["code"] == "PROMO_CODE_CONFLICT"

        list_resp = await client.get(
            "/api/v1/admin/promotions?is_active=true&code=save",
            headers=mgr_headers,
        )
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1

        patch_resp = await client.patch(
            f"/api/v1/admin/promotions/{promo_id}",
            json={"min_order_eur": "30.00"},
            headers=mgr_headers,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["min_order_eur"] == "30.00"
        assert len(state.audit_logs) == 2


@pytest.mark.api
async def test_customer_promo_validate_and_cart_promo_endpoints() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    manager, _staff, customer, product_ids = _seed_users_and_catalogue(state)
    app, settings = _create_test_app(state)

    mgr_headers = _auth_headers(settings, manager)
    cust_headers = _auth_headers(settings, customer)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        create_promo = await client.post(
            "/api/v1/admin/promotions",
            json={
                "code": "PENNYSPLIT",
                "discount_type": "FIXED_AMOUNT",
                "discount_value": "1.00",
                "min_order_eur": "30.00",
                "starts_at": (now - timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(days=5)).isoformat(),
            },
            headers=mgr_headers,
        )
        assert create_promo.status_code == 201

        # Add 2 products (20.00 merchandise + 0.50 DRS) -> min_order_eur not met yet
        for pid in product_ids[:2]:
            add_resp = await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(pid), "quantity": "1"},
                headers=cust_headers,
            )
            assert add_resp.status_code == 200

        unknown_resp = await client.post(
            "/api/v1/cart/promo",
            json={"code": "NOSUCHPROMO"},
            headers=cust_headers,
        )
        assert unknown_resp.status_code == 404
        assert unknown_resp.json()["error"]["code"] == "PROMO_NOT_FOUND"

        below_min = await client.post(
            "/api/v1/cart/promo",
            json={"code": "pennysplit"},
            headers=cust_headers,
        )
        assert below_min.status_code == 422
        assert below_min.json()["error"]["code"] == "PROMO_MIN_ORDER_NOT_MET"

        # Caller-provided subtotals are ignored; server cart stays authoritative
        spoofed_validate = await client.post(
            "/api/v1/promotions/validate",
            json={"code": "pennysplit", "line_subtotals_incl_vat": ["999.00"]},
            headers=cust_headers,
        )
        assert spoofed_validate.status_code == 200
        spoofed_json = spoofed_validate.json()
        assert spoofed_json["valid"] is False
        assert spoofed_json["reason_code"] == "PROMO_MIN_ORDER_NOT_MET"
        assert spoofed_json["redemption_advisory"] is True
        assert spoofed_json["merchandise_subtotal_incl_vat"] == "20.00"

        # Add 3rd product -> 30.00 merchandise + 0.50 DRS
        add_third = await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(product_ids[2]), "quantity": "1"},
            headers=cust_headers,
        )
        assert add_third.status_code == 200

        preview_resp = await client.post(
            "/api/v1/promotions/validate",
            json={"code": "pennysplit"},
            headers=cust_headers,
        )
        assert preview_resp.status_code == 200
        preview = preview_resp.json()
        assert preview["valid"] is True
        assert preview["redemption_advisory"] is True
        assert preview["discount_amount"] == "1.00"
        assert preview["line_allocations"] == ["0.34", "0.33", "0.33"]

        apply_resp = await client.post(
            "/api/v1/cart/promo",
            json={"code": " pennysplit "},
            headers=cust_headers,
        )
        assert apply_resp.status_code == 200
        cart = apply_resp.json()
        assert cart["promo_code"] == "PENNYSPLIT"
        assert cart["discount_amount"] == "1.00"
        assert cart["subtotal_incl_vat"] == "30.00"
        assert cart["deposit_total"] == "0.50"
        assert cart["estimated_total_incl_vat"] == "29.50"
        assert [item["discount_allocated"] for item in cart["items"]] == ["0.34", "0.33", "0.33"]

        remove_resp = await client.delete("/api/v1/cart/promo", headers=cust_headers)
        assert remove_resp.status_code == 200
        cleared = remove_resp.json()
        assert cleared["promo_code"] is None
        assert cleared["discount_amount"] == "0.00"
        assert cleared["estimated_total_incl_vat"] == "30.50"


@pytest.mark.api
async def test_promotions_3g8_detail_redemptions_and_customer_active_endpoints() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    manager, staff, customer, _product_ids = _seed_users_and_catalogue(state)
    app, settings = _create_test_app(state)

    mgr_headers = _auth_headers(settings, manager)
    staff_headers = _auth_headers(settings, staff)
    cust_headers = _auth_headers(settings, customer)

    promo_id = uuid4()
    state.promos_by_id[promo_id] = PromotionModel(
        id=promo_id,
        code="SPRING15",
        discount_type="PERCENTAGE",
        discount_value=Decimal("15.00"),
        min_order_eur=Decimal("20.00"),
        max_discount_eur=Decimal("10.00"),
        max_total_uses=5,
        max_uses_per_customer=1,
        current_uses=2,
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(days=3),
        is_active=True,
    )
    customer_profile_id = state.profiles[customer.id].id
    state.redemptions[(promo_id, customer_profile_id)] = 1
    state.redemption_rows.append(
        AdminPromotionRedemptionRow(
            id=uuid4(),
            promotion_id=promo_id,
            order_id=uuid4(),
            order_number="ORD-SPRING-1",
            order_status="DELIVERED",
            customer_id=customer_profile_id,
            customer_email=customer.email,
            discount_applied_eur=Decimal("6.00"),
            created_at=now - timedelta(minutes=20),
        )
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # Anonymous & authenticated active offers
        anon_active = await client.get("/api/v1/promotions/active")
        assert anon_active.status_code == 200
        assert anon_active.json()["total"] == 1
        assert anon_active.json()["items"][0]["code"] == "SPRING15"
        assert anon_active.json()["items"][0]["customer_redemptions_used"] is None

        cust_active = await client.get("/api/v1/promotions/active", headers=cust_headers)
        assert cust_active.status_code == 200
        item = cust_active.json()["items"][0]
        assert item["customer_redemptions_used"] == 1
        assert item["remaining_uses_for_customer"] == 0
        assert item["eligible_for_customer"] is False

        # RBAC on detail & redemptions endpoints
        assert (await client.get(f"/api/v1/admin/promotions/{promo_id}")).status_code == 401
        assert (
            await client.get(f"/api/v1/admin/promotions/{promo_id}", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.get(f"/api/v1/admin/promotions/{promo_id}", headers=staff_headers)
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/admin/promotions/{promo_id}/redemptions", headers=staff_headers
            )
        ).status_code == 403

        detail_resp = await client.get(f"/api/v1/admin/promotions/{promo_id}", headers=mgr_headers)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["promotion"]["lifecycle_status"] == "LIVE"
        assert detail_resp.json()["redemption_count"] == 1
        assert detail_resp.json()["total_discount_granted_eur"] == "6.00"

        redemptions_resp = await client.get(
            f"/api/v1/admin/promotions/{promo_id}/redemptions", headers=mgr_headers
        )
        assert redemptions_resp.status_code == 200
        assert redemptions_resp.json()["total"] == 1
        assert redemptions_resp.json()["items"][0]["order_number"] == "ORD-SPRING-1"

        # Invalid max_total_uses < current_uses rejected cleanly
        bad_patch = await client.patch(
            f"/api/v1/admin/promotions/{promo_id}",
            json={"max_total_uses": 1},
            headers=mgr_headers,
        )
        assert bad_patch.status_code == 422
        assert bad_patch.json()["error"]["code"] == "INVALID_PROMOTION_LIMIT"
