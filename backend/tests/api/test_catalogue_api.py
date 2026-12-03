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
from app.modules.catalogue.dependencies import get_catalogue_service
from app.modules.catalogue.models import CategoryModel, ProductModel
from app.modules.catalogue.schemas import ProductSortOrder
from app.modules.catalogue.service import CatalogueService
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import TaxCategoryModel
from httpx import ASGITransport, AsyncClient


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False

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
        self.committed = True

    async def rollback(self) -> None:
        return None


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.users: dict[UUID, UserModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.audit_logs: list[AuditLogModel] = []
        self.now = now


class _MemoryCatalogueRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_active_categories(self) -> list[CategoryModel]:
        return sorted(
            [c for c in self._state.categories.values() if c.is_active],
            key=lambda c: (c.sort_order, c.name),
        )

    async def get_category_by_id(
        self, category_id: UUID, *, for_update: bool = False
    ) -> CategoryModel | None:
        _ = for_update
        return self._state.categories.get(category_id)

    async def get_category_by_slug(self, slug: str) -> CategoryModel | None:
        return next((c for c in self._state.categories.values() if c.slug == slug), None)

    async def list_child_category_ids(self, parent_id: UUID) -> list[UUID]:
        return [c.id for c in self._state.categories.values() if c.parent_id == parent_id]

    async def has_child_categories(self, category_id: UUID) -> bool:
        return any(c.parent_id == category_id for c in self._state.categories.values())

    async def has_products_in_category(self, category_id: UUID) -> bool:
        return any(p.category_id == category_id for p in self._state.products.values())

    async def add_category(self, category: CategoryModel) -> CategoryModel:
        self._state.categories[category.id] = category
        return category

    async def delete_category(self, category: CategoryModel) -> None:
        self._state.categories.pop(category.id, None)

    async def get_tax_category_by_id(self, tax_category_id: UUID) -> TaxCategoryModel | None:
        return self._state.tax_categories.get(tax_category_id)

    async def get_product_by_sku(self, sku: str) -> ProductModel | None:
        return next((p for p in self._state.products.values() if p.sku == sku), None)

    async def get_product_by_slug(self, slug: str) -> ProductModel | None:
        return next((p for p in self._state.products.values() if p.slug == slug), None)

    async def add_product(self, product: ProductModel) -> ProductModel:
        self._state.products[product.id] = product
        return product

    async def add_inventory_item(self, item: InventoryItemModel) -> InventoryItemModel:
        self._state.inventory[item.product_id] = item
        return item

    async def get_product_detail(
        self,
        product_id: UUID,
        *,
        include_inactive: bool = False,
        for_update: bool = False,
    ) -> tuple[ProductModel, TaxCategoryModel, InventoryItemModel] | None:
        _ = for_update
        p = self._state.products.get(product_id)
        if p is None or (not include_inactive and not p.is_active):
            return None
        return p, self._state.tax_categories[p.tax_category_id], self._state.inventory[p.id]

    async def list_products(
        self,
        *,
        q: str | None,
        category_ids: list[UUID] | None,
        dietary: list[str] | None,
        in_stock_only: bool,
        sort: ProductSortOrder,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]], int]:
        rows: list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]] = []
        for p in self._state.products.values():
            if not p.is_active:
                continue
            if category_ids is not None and p.category_id not in category_ids:
                continue
            if dietary and not set(dietary).issubset(set(p.dietary_tags)):
                continue
            inv = self._state.inventory[p.id]
            if in_stock_only and inv.on_hand_qty - inv.reserved_qty <= Decimal("0"):
                continue
            if q and q.lower() not in f"{p.name} {p.brand or ''} {p.description or ''}".lower():
                continue
            rows.append((p, self._state.tax_categories[p.tax_category_id], inv))
        if sort == ProductSortOrder.PRICE_ASC:
            rows.sort(key=lambda r: r[0].unit_price_incl_vat)
        else:
            rows.sort(key=lambda r: r[0].name)
        return rows[offset : offset + limit], len(rows)


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _StubAuthService:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        u = self._state.users[user_id]
        return AuthenticatedUserResponse(
            id=u.id,
            email=u.email,
            role=UserRole(u.role),
            is_active=u.is_active,
            email_verified_at=u.email_verified_at,
            created_at=u.created_at,
        )


def _create_catalogue_client() -> tuple[AsyncClient, _MemoryState, dict[UserRole, str], UUID]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    now = datetime.now(UTC)
    state = _MemoryState(now)

    tax_cat = TaxCategoryModel(
        id=uuid4(),
        code="ZERO",
        name="Zero VAT",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    state.tax_categories[tax_cat.id] = tax_cat

    tokens: dict[UserRole, str] = {}
    for role in (UserRole.CUSTOMER, UserRole.PICKER_STAFF, UserRole.STORE_MANAGER, UserRole.ADMIN):
        uid = uuid4()
        state.users[uid] = UserModel(
            id=uid,
            email=f"{role.value.lower()}@grocerystore.ie",
            password_hash="hashed",
            role=role.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        tokens[role] = create_access_token(subject=str(uid), role=role, settings=settings, now=now)

    service = CatalogueService(
        uow_factory=lambda: _FakeUoW(),  # type: ignore[arg-type,return-value]
        catalogue_repo_factory=lambda _s: _MemoryCatalogueRepo(state),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        clock=lambda: now,
    )
    app.dependency_overrides[get_auth_service] = lambda: _StubAuthService(state)
    app.dependency_overrides[get_catalogue_service] = lambda: service

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, state, tokens, tax_cat.id


@pytest.mark.api
async def test_catalogue_rbac_and_public_storefront_endpoints() -> None:
    client, state, tokens, tax_id = _create_catalogue_client()

    async with client:
        # Unauthenticated, CUSTOMER, and PICKER_STAFF are blocked from admin endpoints
        assert (
            await client.post("/api/v1/admin/categories", json={"name": "Produce"})
        ).status_code == 401

        for denied_role in (UserRole.CUSTOMER, UserRole.PICKER_STAFF):
            resp = await client.post(
                "/api/v1/admin/categories",
                json={"name": "Produce"},
                headers={"Authorization": f"Bearer {tokens[denied_role]}"},
            )
            assert resp.status_code == 403

        manager_headers = {"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"}
        dept_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Fresh Produce", "sort_order": 1},
            headers=manager_headers,
        )
        assert dept_resp.status_code == 201
        dept_id = dept_resp.json()["id"]

        prod_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": dept_id,
                "tax_category_id": str(tax_id),
                "sku": "BAN-001",
                "name": "Organic Fairtrade Bananas",
                "brand": "Fyffes",
                "pricing_unit": "UNIT",
                "unit_display_label": "6 pack",
                "unit_price_incl_vat": "2.25",
                "dietary_tags": ["VEGAN", "GLUTEN_FREE"],
                "initial_stock_qty": "15.000",
            },
            headers=manager_headers,
        )
        assert prod_resp.status_code == 201
        prod_id = prod_resp.json()["id"]

        # Public endpoints work without Authorization header
        tree_resp = await client.get("/api/v1/categories")
        assert tree_resp.status_code == 200
        assert len(tree_resp.json()) == 1

        list_resp = await client.get(
            "/api/v1/products",
            params={"q": "Bananas", "dietary": "VEGAN", "in_stock_only": "true"},
        )
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1
        assert list_resp.json()["items"][0]["unit_price_incl_vat"] == "2.25"

        detail_resp = await client.get(f"/api/v1/products/{prod_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["available_qty"] == "15.000"

        # Soft deactivate product -> public detail returns 404
        patch_resp = await client.patch(
            f"/api/v1/admin/products/{prod_id}",
            json={"is_active": False},
            headers={"Authorization": f"Bearer {tokens[UserRole.ADMIN]}"},
        )
        assert patch_resp.status_code == 200
        assert (await client.get(f"/api/v1/products/{prod_id}")).status_code == 404
        assert len(state.audit_logs) == 3
