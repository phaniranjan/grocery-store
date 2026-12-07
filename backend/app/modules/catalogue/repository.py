from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, Integer, String, cast, func, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import CatalogueMediaAssetModel, CategoryModel, ProductModel
from app.modules.catalogue.schemas import ProductSortOrder
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import TaxCategoryModel


class CatalogueRepository(Protocol):
    """Persistence contract for categories and catalogue products (never commits)."""

    async def list_active_categories(self) -> list[CategoryModel]: ...

    async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]: ...

    async def get_category_by_id(
        self,
        category_id: UUID,
        *,
        for_update: bool = False,
    ) -> CategoryModel | None: ...

    async def get_category_by_slug(self, slug: str) -> CategoryModel | None: ...

    async def list_child_category_ids(self, parent_id: UUID) -> list[UUID]: ...

    async def has_child_categories(self, category_id: UUID) -> bool: ...

    async def has_products_in_category(self, category_id: UUID) -> bool: ...

    async def add_category(self, category: CategoryModel) -> CategoryModel: ...

    async def delete_category(self, category: CategoryModel) -> None: ...

    async def get_tax_category_by_id(self, tax_category_id: UUID) -> TaxCategoryModel | None: ...

    async def get_product_by_sku(self, sku: str) -> ProductModel | None: ...

    async def get_product_by_slug(self, slug: str) -> ProductModel | None: ...

    async def add_product(self, product: ProductModel) -> ProductModel: ...

    async def add_inventory_item(self, item: InventoryItemModel) -> InventoryItemModel: ...

    async def add_media_asset(
        self, asset: CatalogueMediaAssetModel
    ) -> CatalogueMediaAssetModel: ...

    async def get_media_asset_by_id(
        self, asset_id: UUID
    ) -> CatalogueMediaAssetModel | None: ...

    async def get_media_asset_by_storage_key(
        self, storage_key: str
    ) -> CatalogueMediaAssetModel | None: ...

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None: ...

    async def get_product_detail(
        self,
        product_id: UUID,
        *,
        include_inactive: bool = False,
        for_update: bool = False,
    ) -> tuple[ProductModel, TaxCategoryModel, InventoryItemModel] | None: ...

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
    ) -> tuple[list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]], int]: ...


class SqlAlchemyCatalogueRepository:
    """Async SQLAlchemy repository for categories, products, and stock joins."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active_categories(self) -> list[CategoryModel]:
        return await self.list_categories(include_inactive=False)

    async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]:
        stmt = select(CategoryModel)
        if not include_inactive:
            stmt = stmt.where(CategoryModel.is_active.is_(True))
        stmt = stmt.order_by(CategoryModel.sort_order.asc(), CategoryModel.name.asc())
        return list((await self._session.scalars(stmt)).all())

    async def get_category_by_id(
        self,
        category_id: UUID,
        *,
        for_update: bool = False,
    ) -> CategoryModel | None:
        stmt = select(CategoryModel).where(CategoryModel.id == category_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_category_by_slug(self, slug: str) -> CategoryModel | None:
        stmt = select(CategoryModel).where(CategoryModel.slug == slug)
        return (await self._session.scalars(stmt)).first()

    async def list_child_category_ids(self, parent_id: UUID) -> list[UUID]:
        stmt = select(CategoryModel.id).where(CategoryModel.parent_id == parent_id)
        return list((await self._session.scalars(stmt)).all())

    async def has_child_categories(self, category_id: UUID) -> bool:
        stmt = select(CategoryModel.id).where(CategoryModel.parent_id == category_id).limit(1)
        return (await self._session.scalar(stmt)) is not None

    async def has_products_in_category(self, category_id: UUID) -> bool:
        stmt = select(ProductModel.id).where(ProductModel.category_id == category_id).limit(1)
        return (await self._session.scalar(stmt)) is not None

    async def add_category(self, category: CategoryModel) -> CategoryModel:
        self._session.add(category)
        await self._session.flush()
        return category

    async def delete_category(self, category: CategoryModel) -> None:
        await self._session.delete(category)
        await self._session.flush()

    async def get_tax_category_by_id(self, tax_category_id: UUID) -> TaxCategoryModel | None:
        stmt = select(TaxCategoryModel).where(TaxCategoryModel.id == tax_category_id)
        return (await self._session.scalars(stmt)).first()

    async def get_product_by_sku(self, sku: str) -> ProductModel | None:
        stmt = select(ProductModel).where(ProductModel.sku == sku)
        return (await self._session.scalars(stmt)).first()

    async def get_product_by_slug(self, slug: str) -> ProductModel | None:
        stmt = select(ProductModel).where(ProductModel.slug == slug)
        return (await self._session.scalars(stmt)).first()

    async def add_product(self, product: ProductModel) -> ProductModel:
        self._session.add(product)
        await self._session.flush()
        return product

    async def add_inventory_item(self, item: InventoryItemModel) -> InventoryItemModel:
        self._session.add(item)
        await self._session.flush()
        return item

    async def add_media_asset(
        self, asset: CatalogueMediaAssetModel
    ) -> CatalogueMediaAssetModel:
        self._session.add(asset)
        await self._session.flush()
        return asset

    async def get_media_asset_by_id(
        self, asset_id: UUID
    ) -> CatalogueMediaAssetModel | None:
        stmt = select(CatalogueMediaAssetModel).where(CatalogueMediaAssetModel.id == asset_id)
        return (await self._session.scalars(stmt)).first()

    async def get_media_asset_by_storage_key(
        self, storage_key: str
    ) -> CatalogueMediaAssetModel | None:
        stmt = select(CatalogueMediaAssetModel).where(
            CatalogueMediaAssetModel.storage_key == storage_key
        )
        return (await self._session.scalars(stmt)).first()

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        await self._session.delete(asset)
        await self._session.flush()

    async def get_product_detail(
        self,
        product_id: UUID,
        *,
        include_inactive: bool = False,
        for_update: bool = False,
    ) -> tuple[ProductModel, TaxCategoryModel, InventoryItemModel] | None:
        stmt = (
            select(ProductModel, TaxCategoryModel, InventoryItemModel)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(ProductModel.id == product_id)
        )
        if not include_inactive:
            stmt = stmt.where(ProductModel.is_active.is_(True))
        if for_update:
            stmt = stmt.with_for_update(of=ProductModel)

        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1], row[2]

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
        filters: list[ColumnElement[bool]] = []
        if is_active is not None:
            filters.append(ProductModel.is_active.is_(is_active))
        elif not include_inactive:
            filters.append(ProductModel.is_active.is_(True))

        if tax_category_id is not None:
            filters.append(ProductModel.tax_category_id == tax_category_id)

        if category_ids is not None:
            filters.append(ProductModel.category_id.in_(category_ids))

        if dietary:
            filters.append(ProductModel.dietary_tags.contains(cast(dietary, ARRAY(String))))

        if in_stock_only:
            filters.append((InventoryItemModel.on_hand_qty - InventoryItemModel.reserved_qty) > 0)

        cleaned_q = q.strip() if q else ""
        tsv_expr = func.to_tsvector(
            "english",
            func.coalesce(ProductModel.name, "")
            + " "
            + func.coalesce(ProductModel.brand, "")
            + " "
            + func.coalesce(ProductModel.description, ""),
        )
        ts_query = func.websearch_to_tsquery("english", cleaned_q) if cleaned_q else None

        if cleaned_q and ts_query is not None:
            like_pattern = f"%{cleaned_q}%"
            filters.append(
                or_(
                    tsv_expr.op("@@")(ts_query),
                    ProductModel.name.ilike(like_pattern),
                    ProductModel.brand.ilike(like_pattern),
                    func.similarity(ProductModel.name, cleaned_q) > 0.25,
                    func.similarity(func.coalesce(ProductModel.brand, ""), cleaned_q) > 0.30,
                )
            )

        count_stmt = (
            select(cast(func.count(), Integer))
            .select_from(ProductModel)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(*filters)
        )
        total = int((await self._session.scalar(count_stmt)) or 0)

        data_stmt = (
            select(ProductModel, TaxCategoryModel, InventoryItemModel)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(*filters)
        )

        if sort == ProductSortOrder.PRICE_ASC:
            data_stmt = data_stmt.order_by(
                ProductModel.unit_price_incl_vat.asc(), ProductModel.name.asc()
            )
        elif sort == ProductSortOrder.PRICE_DESC:
            data_stmt = data_stmt.order_by(
                ProductModel.unit_price_incl_vat.desc(), ProductModel.name.asc()
            )
        elif sort == ProductSortOrder.NEWEST:
            data_stmt = data_stmt.order_by(ProductModel.created_at.desc(), ProductModel.name.asc())
        elif sort == ProductSortOrder.RELEVANCE and cleaned_q and ts_query is not None:
            rank_score = func.ts_rank(tsv_expr, ts_query) + func.greatest(
                func.similarity(ProductModel.name, cleaned_q),
                func.similarity(func.coalesce(ProductModel.brand, ""), cleaned_q),
            )
            data_stmt = data_stmt.order_by(rank_score.desc(), ProductModel.name.asc())
        else:
            data_stmt = data_stmt.order_by(ProductModel.name.asc())

        data_stmt = data_stmt.limit(limit).offset(offset)
        rows = [(r[0], r[1], r[2]) for r in (await self._session.execute(data_stmt)).all()]
        return rows, total
