from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import cast
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import (
    CatalogueMediaAssetModel,
    CategoryModel,
    PricingUnit,
    ProductModel,
)
from app.modules.catalogue.schemas import (
    CategoryCreateRequest,
    CategoryTreeNodeResponse,
    CategoryUpdateRequest,
    ProductCreateRequest,
    ProductListQuery,
    ProductSortOrder,
    ProductUpdateRequest,
)
from app.modules.catalogue.service import CatalogueService
from app.modules.catalogue.storage import LocalMediaStorageProvider, validate_and_sniff_image
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import TaxCategoryModel
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import DetachedInstanceError


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False
        self.rollback_count = 0

    async def __aenter__(self) -> "_FakeUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if not self.committed and not self.rolled_back:
            await self.rollback()

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True
        self.rollback_count += 1


class _InMemoryCatalogueStore:
    def __init__(self) -> None:
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.media_assets: dict[UUID, CatalogueMediaAssetModel] = {}
        self.audit_logs: list[AuditLogModel] = []


class _FakeCatalogueRepo:
    def __init__(self, store: _InMemoryCatalogueStore) -> None:
        self._store = store

    async def list_active_categories(self) -> list[CategoryModel]:
        return await self.list_categories(include_inactive=False)

    async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]:
        return sorted(
            [
                c
                for c in self._store.categories.values()
                if include_inactive or c.is_active
            ],
            key=lambda c: (c.sort_order, c.name),
        )

    async def get_category_by_id(
        self, category_id: UUID, *, for_update: bool = False
    ) -> CategoryModel | None:
        _ = for_update
        return self._store.categories.get(category_id)

    async def get_category_by_slug(self, slug: str) -> CategoryModel | None:
        for cat in self._store.categories.values():
            if cat.slug == slug:
                return cat
        return None

    async def list_child_category_ids(self, parent_id: UUID) -> list[UUID]:
        return [c.id for c in self._store.categories.values() if c.parent_id == parent_id]

    async def has_child_categories(self, category_id: UUID) -> bool:
        return any(c.parent_id == category_id for c in self._store.categories.values())

    async def has_products_in_category(self, category_id: UUID) -> bool:
        return any(p.category_id == category_id for p in self._store.products.values())

    async def add_category(self, category: CategoryModel) -> CategoryModel:
        self._store.categories[category.id] = category
        return category

    async def delete_category(self, category: CategoryModel) -> None:
        self._store.categories.pop(category.id, None)

    async def get_tax_category_by_id(self, tax_category_id: UUID) -> TaxCategoryModel | None:
        return self._store.tax_categories.get(tax_category_id)

    async def get_product_by_sku(self, sku: str) -> ProductModel | None:
        for p in self._store.products.values():
            if p.sku == sku:
                return p
        return None

    async def get_product_by_slug(self, slug: str) -> ProductModel | None:
        for p in self._store.products.values():
            if p.slug == slug:
                return p
        return None

    async def add_product(self, product: ProductModel) -> ProductModel:
        self._store.products[product.id] = product
        return product

    async def add_inventory_item(self, item: InventoryItemModel) -> InventoryItemModel:
        self._store.inventory[item.product_id] = item
        return item

    async def add_media_asset(
        self, asset: CatalogueMediaAssetModel
    ) -> CatalogueMediaAssetModel:
        self._store.media_assets[asset.id] = asset
        return asset

    async def get_media_asset_by_id(
        self, asset_id: UUID
    ) -> CatalogueMediaAssetModel | None:
        return self._store.media_assets.get(asset_id)

    async def get_media_asset_by_storage_key(
        self, storage_key: str
    ) -> CatalogueMediaAssetModel | None:
        return next(
            (a for a in self._store.media_assets.values() if a.storage_key == storage_key),
            None,
        )

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        self._store.media_assets.pop(asset.id, None)

    async def get_product_detail(
        self,
        product_id: UUID,
        *,
        include_inactive: bool = False,
        for_update: bool = False,
    ) -> tuple[ProductModel, TaxCategoryModel, InventoryItemModel] | None:
        _ = for_update
        product = self._store.products.get(product_id)
        if product is None or (not include_inactive and not product.is_active):
            return None
        tax_cat = self._store.tax_categories[product.tax_category_id]
        inv = self._store.inventory[product.id]
        return product, tax_cat, inv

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
        for p in self._store.products.values():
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
            inv = self._store.inventory[p.id]
            available = inv.on_hand_qty - inv.reserved_qty
            if in_stock_only and available <= Decimal("0"):
                continue
            if q:
                needle = q.strip().lower()
                haystack = f"{p.name} {p.brand or ''} {p.description or ''}".lower()
                if needle not in haystack:
                    continue
            tax_cat = self._store.tax_categories[p.tax_category_id]
            rows.append((p, tax_cat, inv))

        if sort == ProductSortOrder.PRICE_ASC:
            rows.sort(key=lambda r: (r[0].unit_price_incl_vat, r[0].name))
        elif sort == ProductSortOrder.PRICE_DESC:
            rows.sort(key=lambda r: (-r[0].unit_price_incl_vat, r[0].name))
        elif sort == ProductSortOrder.NEWEST:
            rows.sort(key=lambda r: r[0].created_at, reverse=True)
        else:
            rows.sort(key=lambda r: r[0].name)

        total = len(rows)
        return rows[offset : offset + limit], total


class _FakeAuditRepo:
    def __init__(self, store: _InMemoryCatalogueStore) -> None:
        self._store = store

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._store.audit_logs.append(entry)
        return entry


def _seed_tax_category(store: _InMemoryCatalogueStore) -> TaxCategoryModel:
    tax_cat = TaxCategoryModel(
        id=uuid4(),
        code="ZERO",
        name="Zero Rated Food",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    store.tax_categories[tax_cat.id] = tax_cat
    return tax_cat


def _build_service(
    store: _InMemoryCatalogueStore,
    uow_log: list[_FakeUoW],
    now: datetime,
) -> CatalogueService:
    def uow_factory() -> _FakeUoW:
        uow = _FakeUoW()
        uow_log.append(uow)
        return uow

    return CatalogueService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        catalogue_repo_factory=lambda _s: _FakeCatalogueRepo(store),
        audit_repo_factory=lambda _s: _FakeAuditRepo(store),
        clock=lambda: now,
    )


@pytest.mark.unit
async def test_category_two_level_tree_hierarchy_guards_and_delete_protection() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCatalogueStore()
    uow_log: list[_FakeUoW] = []
    service = _build_service(store, uow_log, now)
    actor_id = uuid4()

    dept = await service.create_category(
        CategoryCreateRequest(name="Fruit & Veg", sort_order=1),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="192.0.2.1",
        request_id="req-cat-1",
    )
    assert dept.slug == "fruit-veg"

    leaf = await service.create_category(
        CategoryCreateRequest(name="Organic Berries", parent_id=dept.id, sort_order=2),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="192.0.2.1",
        request_id="req-cat-2",
    )

    other_dept = await service.create_category(
        CategoryCreateRequest(name="Dairy & Eggs", sort_order=2),
        actor_user_id=actor_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id=None,
    )

    # 3rd-level nesting is rejected
    with pytest.raises(ValidationDomainError) as depth_exc:
        await service.create_category(
            CategoryCreateRequest(name="Strawberries", parent_id=leaf.id),
            actor_user_id=actor_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )
    assert depth_exc.value.code == "INVALID_CATEGORY_HIERARCHY"

    # Self-parenting and reparenting a root that has children are rejected
    with pytest.raises(ValidationDomainError):
        await service.update_category(
            dept.id,
            CategoryUpdateRequest(parent_id=dept.id),
            actor_user_id=actor_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )
    with pytest.raises(ValidationDomainError):
        await service.update_category(
            dept.id,
            CategoryUpdateRequest(parent_id=other_dept.id),
            actor_user_id=actor_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

    # Cannot delete parent category while child category exists
    with pytest.raises(ConflictError) as in_use_exc:
        await service.delete_category(
            dept.id,
            actor_user_id=actor_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )
    assert in_use_exc.value.code == "CATEGORY_IN_USE"

    tree = await service.list_category_tree()
    assert [node.name for node in tree] == ["Fruit & Veg", "Dairy & Eggs"]
    assert [child.name for child in tree[0].children] == ["Organic Berries"]

    # Deleting empty leaf succeeds and writes audit log
    await service.delete_category(
        leaf.id,
        actor_user_id=actor_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-cat-del",
    )
    assert leaf.id not in store.categories
    assert store.audit_logs[-1].action == "CATEGORY_DELETED"


@pytest.mark.unit
async def test_product_creation_inventory_sync_validation_and_soft_deactivation() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCatalogueStore()
    uow_log: list[_FakeUoW] = []
    service = _build_service(store, uow_log, now)
    tax_cat = _seed_tax_category(store)
    actor_id = uuid4()

    cat = await service.create_category(
        CategoryCreateRequest(name="Dairy", sort_order=1),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )

    # KG products require estimated_weight_grams > 0
    with pytest.raises(ValidationError):
        ProductCreateRequest(
            category_id=cat.id,
            tax_category_id=tax_cat.id,
            sku="BEEF-001",
            name="Irish Sirloin Steak",
            pricing_unit=PricingUnit.KG,
            unit_display_label="per kg",
            unit_price_incl_vat=Decimal("18.50"),
        )

    created = await service.create_product(
        ProductCreateRequest(
            category_id=cat.id,
            tax_category_id=tax_cat.id,
            sku="MILK-1L",
            name="Avonmore Whole Milk",
            brand="Avonmore",
            description="Fresh Irish whole milk 1L",
            pricing_unit=PricingUnit.UNIT,
            unit_display_label="1L",
            unit_price_incl_vat=Decimal("1.49"),
            deposit_amount_eur=Decimal("0.00"),
            allergens=["milk"],
            dietary_tags=["vegetarian"],
            initial_stock_qty=Decimal("12.000"),
            low_stock_threshold=Decimal("3.000"),
        ),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="192.0.2.5",
        request_id="req-prod-1",
    )

    assert created.slug == "avonmore-whole-milk"
    assert created.unit_price_incl_vat == Decimal("1.49")
    assert created.available_qty == Decimal("12.000")
    assert created.in_stock is True
    assert created.tax_category.code == "ZERO"
    assert store.inventory[created.id].on_hand_qty == Decimal("12.000")

    # Deactivation hides product from public storefront while keeping DB record intact
    deactivated = await service.update_product(
        created.id,
        ProductUpdateRequest(is_active=False),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="req-prod-2",
    )
    assert deactivated.is_active is False

    with pytest.raises(NotFoundError):
        await service.get_public_product(created.id)

    listed = await service.list_public_products(ProductListQuery())
    assert listed.total == 0
    assert created.id in store.products


@pytest.mark.unit
async def test_product_sku_race_rolls_back_transaction_explicitly() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCatalogueStore()
    uow_log: list[_FakeUoW] = []
    tax_cat = _seed_tax_category(store)
    cat = CategoryModel(
        id=uuid4(),
        name="Bakery",
        slug="bakery",
        sort_order=1,
        is_active=True,
        created_at=now,
    )
    store.categories[cat.id] = cat

    class _RacingRepo(_FakeCatalogueRepo):
        async def add_product(self, product: ProductModel) -> ProductModel:
            raise IntegrityError("INSERT INTO products ...", {}, Exception("uq_products_sku"))

    def uow_factory() -> _FakeUoW:
        uow = _FakeUoW()
        uow_log.append(uow)
        return uow

    service = CatalogueService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        catalogue_repo_factory=lambda _s: _RacingRepo(store),
        audit_repo_factory=lambda _s: _FakeAuditRepo(store),
        clock=lambda: now,
    )

    with pytest.raises(ConflictError) as exc:
        await service.create_product(
            ProductCreateRequest(
                category_id=cat.id,
                tax_category_id=tax_cat.id,
                sku="SOUR-01",
                name="Sourdough Loaf",
                pricing_unit=PricingUnit.UNIT,
                unit_display_label="800g",
                unit_price_incl_vat=Decimal("3.75"),
            ),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

    assert exc.value.code == "PRODUCT_CONFLICT"
    assert uow_log[-1].rollback_count == 1


@pytest.mark.unit
async def test_list_category_tree_builds_dtos_before_uow_session_closes() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCatalogueStore()
    dept = CategoryModel(
        id=uuid4(),
        parent_id=None,
        name="Bakery",
        slug="bakery",
        image_url=None,
        sort_order=1,
        is_active=True,
        created_at=now,
    )
    child = CategoryModel(
        id=uuid4(),
        parent_id=dept.id,
        name="Artisan Bread",
        slug="artisan-bread",
        image_url=None,
        sort_order=2,
        is_active=True,
        created_at=now,
    )
    inactive_child = CategoryModel(
        id=uuid4(),
        parent_id=dept.id,
        name="Seasonal Pastries",
        slug="seasonal-pastries",
        image_url=None,
        sort_order=3,
        is_active=False,
        created_at=now,
    )
    store.categories[dept.id] = dept
    store.categories[child.id] = child
    store.categories[inactive_child.id] = inactive_child

    class _ClosingUoW(_FakeUoW):
        def __init__(self) -> None:
            super().__init__()
            self.closed = False
            self.session = self

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc_val: BaseException | None,
            exc_tb: TracebackType | None,
        ) -> None:
            await super().__aexit__(exc_type, exc_val, exc_tb)
            self.closed = True

    class _DetachedGuardCategory:
        """Proxy simulating SQLAlchemy rollback/close expiring and detaching ORM models."""

        def __init__(self, category: CategoryModel, uow: _ClosingUoW) -> None:
            self._category = category
            self._uow = uow

        def __getattr__(self, name: str) -> object:
            if self._uow.closed:
                raise DetachedInstanceError(
                    f"Instance <CategoryModel> is not bound to a Session; "
                    f"attribute refresh operation cannot proceed for '{name}'."
                )
            return getattr(self._category, name)

    class _SessionGuardedRepo(_FakeCatalogueRepo):
        def __init__(self, mem_store: _InMemoryCatalogueStore, uow: _ClosingUoW) -> None:
            super().__init__(mem_store)
            self._uow = uow

        async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]:
            categories = await super().list_categories(include_inactive=include_inactive)
            return [
                cast(CategoryModel, _DetachedGuardCategory(cat, self._uow)) for cat in categories
            ]

    uow_log: list[_ClosingUoW] = []

    def uow_factory() -> _ClosingUoW:
        uow = _ClosingUoW()
        uow_log.append(uow)
        return uow

    service = CatalogueService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        catalogue_repo_factory=lambda session: _SessionGuardedRepo(
            store, cast(_ClosingUoW, session)
        ),
        audit_repo_factory=lambda _s: _FakeAuditRepo(store),
        clock=lambda: now,
    )

    tree = await service.list_category_tree()
    assert uow_log[-1].closed is True
    assert len(tree) == 1
    assert isinstance(tree[0], CategoryTreeNodeResponse)
    assert tree[0].name == "Bakery"
    assert [c.name for c in tree[0].children] == ["Artisan Bread"]


@pytest.mark.unit
async def test_media_storage_validation_lifecycle_and_traversal_guards(tmp_path: Path) -> None:
    provider = LocalMediaStorageProvider(tmp_path)
    now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    store = _InMemoryCatalogueStore()
    uow_log: list[_FakeUoW] = []
    service = CatalogueService(
        uow_factory=lambda: _FakeUoW(),  # type: ignore[arg-type,return-value]
        catalogue_repo_factory=lambda _s: _FakeCatalogueRepo(store),
        audit_repo_factory=lambda _s: _FakeAuditRepo(store),
        clock=lambda: now,
        media_storage=provider,
        max_image_upload_bytes=1024,
    )
    tax_cat = _seed_tax_category(store)
    actor_id = uuid4()

    dept = await service.create_category(
        CategoryCreateRequest(name="Dairy", sort_order=1),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    prod = await service.create_product(
        ProductCreateRequest(
            category_id=dept.id,
            tax_category_id=tax_cat.id,
            sku="MILK-MEDIA-1",
            name="Test Milk",
            unit_display_label="1L",
            unit_price_incl_vat=Decimal("1.99"),
        ),
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )

    with pytest.raises(ValidationDomainError) as empty_exc:
        validate_and_sniff_image(b"", filename="a.png", declared_content_type="image/png")
    assert empty_exc.value.code == "EMPTY_IMAGE_FILE"

    with pytest.raises(ValidationDomainError) as large_exc:
        validate_and_sniff_image(
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048,
            filename="big.png",
            declared_content_type="image/png",
            max_bytes=1024,
        )
    assert large_exc.value.code == "IMAGE_TOO_LARGE"

    with pytest.raises(ValidationDomainError) as traversal_exc:
        await provider.get_bytes("../../etc/passwd")
    assert traversal_exc.value.code == "INVALID_MEDIA_KEY"

    jpeg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    first = await service.upload_product_image(
        prod.id,
        content=jpeg_bytes,
        filename="../../weird\\path/photo.jpeg",
        declared_content_type="image/jpeg",
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    assert first.image_url is not None
    first_key = first.image_url.removeprefix("/api/media/")
    assert (tmp_path / first_key).is_file()
    first_media_id = store.products[prod.id].image_media_id
    assert first_media_id is not None
    assert store.media_assets[first_media_id].original_filename == "photo.jpeg"

    replaced = await service.upload_product_image(
        prod.id,
        content=png_bytes,
        filename="replacement.png",
        declared_content_type="image/png",
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    assert replaced.image_url is not None
    second_key = replaced.image_url.removeprefix("/api/media/")
    assert not (tmp_path / first_key).exists()
    assert (tmp_path / second_key).is_file()

    deleted = await service.delete_product_image(
        prod.id,
        actor_user_id=actor_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    assert deleted.image_url is None
    assert not (tmp_path / second_key).exists()
    assert len(store.media_assets) == 0
    assert len(uow_log) == 0  # direct service call uses inline _FakeUoW
