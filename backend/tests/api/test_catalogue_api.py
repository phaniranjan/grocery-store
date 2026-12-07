from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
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
from app.modules.catalogue.models import CatalogueMediaAssetModel, CategoryModel, ProductModel
from app.modules.catalogue.schemas import ProductSortOrder
from app.modules.catalogue.service import CatalogueService
from app.modules.catalogue.storage import LocalMediaStorageProvider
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
        self.media_assets: dict[UUID, CatalogueMediaAssetModel] = {}
        self.audit_logs: list[AuditLogModel] = []
        self.now = now


class _MemoryCatalogueRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_active_categories(self) -> list[CategoryModel]:
        return await self.list_categories(include_inactive=False)

    async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]:
        return sorted(
            [
                c
                for c in self._state.categories.values()
                if include_inactive or c.is_active
            ],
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

    async def add_media_asset(
        self, asset: CatalogueMediaAssetModel
    ) -> CatalogueMediaAssetModel:
        self._state.media_assets[asset.id] = asset
        return asset

    async def get_media_asset_by_id(
        self, asset_id: UUID
    ) -> CatalogueMediaAssetModel | None:
        return self._state.media_assets.get(asset_id)

    async def get_media_asset_by_storage_key(
        self, storage_key: str
    ) -> CatalogueMediaAssetModel | None:
        return next(
            (a for a in self._state.media_assets.values() if a.storage_key == storage_key),
            None,
        )

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        self._state.media_assets.pop(asset.id, None)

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
        include_inactive: bool = False,
        is_active: bool | None = None,
        tax_category_id: UUID | None = None,
    ) -> tuple[list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]], int]:
        rows: list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]] = []
        for p in self._state.products.values():
            if is_active is not None:
                if p.is_active != is_active:
                    continue
            elif not include_inactive and not p.is_active:
                continue
            if tax_category_id is not None and p.tax_category_id != tax_category_id:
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


def _create_catalogue_client(
    media_root: Path | None = None,
) -> tuple[AsyncClient, _MemoryState, dict[UserRole, str], UUID]:
    settings = Settings(app_env="test", media_local_root=str(media_root) if media_root else "")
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
        media_storage=LocalMediaStorageProvider(media_root),
        max_image_upload_bytes=1024 * 1024,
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


@pytest.mark.api
async def test_admin_catalogue_inactive_visibility_and_image_upload_lifecycle(
    tmp_path: Path,
) -> None:
    client, state, tokens, tax_id = _create_catalogue_client(media_root=tmp_path)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    webp_bytes = b"RIFF\x12\x00\x00\x00WEBP" + b"\x00" * 32

    async with client:
        manager_headers = {"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"}
        picker_headers = {"Authorization": f"Bearer {tokens[UserRole.PICKER_STAFF]}"}

        dept = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Hidden Dept", "is_active": False},
            headers=manager_headers,
        )
        assert dept.status_code == 201
        dept_id = dept.json()["id"]

        prod = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": dept_id,
                "tax_category_id": str(tax_id),
                "sku": "HID-001",
                "name": "Hidden Organic Oats",
                "pricing_unit": "UNIT",
                "unit_display_label": "1kg",
                "unit_price_incl_vat": "3.10",
                "is_active": False,
            },
            headers=manager_headers,
        )
        assert prod.status_code == 201
        prod_id = prod.json()["id"]

        cat_resp = await client.get("/api/v1/admin/categories", headers=picker_headers)
        assert cat_resp.status_code == 403
        prod_list_resp = await client.get("/api/v1/admin/products", headers=picker_headers)
        assert prod_list_resp.status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/products/{prod_id}/image",
                files={"file": ("oats.png", png_bytes, "image/png")},
                headers=picker_headers,
            )
        ).status_code == 403

        admin_cats = await client.get("/api/v1/admin/categories", headers=manager_headers)
        assert admin_cats.status_code == 200
        assert [c["id"] for c in admin_cats.json()] == [dept_id]
        assert (await client.get("/api/v1/categories")).json() == []

        admin_prods = await client.get(
            "/api/v1/admin/products",
            params={"is_active": "false"},
            headers=manager_headers,
        )
        assert admin_prods.status_code == 200
        assert admin_prods.json()["total"] == 1

        bad_svg = await client.post(
            f"/api/v1/admin/products/{prod_id}/image",
            files={"file": ("bad.svg", b"<svg></svg>", "image/svg+xml")},
            headers=manager_headers,
        )
        assert bad_svg.status_code == 422

        spoofed_png = await client.post(
            f"/api/v1/admin/products/{prod_id}/image",
            files={"file": ("fake.png", b"not-actually-a-png", "image/png")},
            headers=manager_headers,
        )
        assert spoofed_png.status_code == 422

        upload_1 = await client.post(
            f"/api/v1/admin/products/{prod_id}/image",
            files={"file": ("../evil/oats.png", png_bytes, "image/png")},
            headers=manager_headers,
        )
        assert upload_1.status_code == 200
        image_url_1 = upload_1.json()["image_url"]
        assert image_url_1.startswith(f"/api/media/products/{prod_id}/")
        assert image_url_1.endswith(".png")
        assert len(state.media_assets) == 1

        media_key_1 = image_url_1.removeprefix("/api/media/")
        fetched_1 = await client.get(f"/api/v1/media/{media_key_1}")
        assert fetched_1.status_code == 200
        assert fetched_1.content == png_bytes
        assert fetched_1.headers["content-type"] == "image/png"

        upload_2 = await client.post(
            f"/api/v1/admin/products/{prod_id}/image",
            files={"file": ("oats.webp", webp_bytes, "image/webp")},
            headers=manager_headers,
        )
        assert upload_2.status_code == 200
        image_url_2 = upload_2.json()["image_url"]
        assert image_url_2 != image_url_1
        assert image_url_2.endswith(".webp")
        assert len(state.media_assets) == 1
        assert (await client.get(f"/api/v1/media/{media_key_1}")).status_code == 404

        media_key_2 = image_url_2.removeprefix("/api/media/")
        fetched_2 = await client.get(f"/api/v1/media/{media_key_2}")
        assert fetched_2.status_code == 200
        assert fetched_2.content == webp_bytes

        deleted = await client.delete(
            f"/api/v1/admin/products/{prod_id}/image",
            headers=manager_headers,
        )
        assert deleted.status_code == 200
        assert deleted.json()["image_url"] is None
        assert len(state.media_assets) == 0
        assert (await client.get(f"/api/v1/media/{media_key_2}")).status_code == 404
