from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import StoreSettingsModel, TaxCategoryModel


class PricingVatRepository(Protocol):
    """Persistence contract for VAT categories, product pricing, and store tax settings."""

    async def list_tax_categories(self, *, active_only: bool = False) -> list[TaxCategoryModel]: ...

    async def get_tax_category_by_id(
        self,
        tax_category_id: UUID,
        *,
        for_update: bool = False,
    ) -> TaxCategoryModel | None: ...

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = False,
    ) -> TaxCategoryModel | None: ...

    async def add_tax_category(self, category: TaxCategoryModel) -> TaxCategoryModel: ...

    async def get_product_with_inventory_for_update(
        self,
        product_id: UUID,
    ) -> tuple[ProductModel, InventoryItemModel] | None: ...

    async def get_store_settings(
        self,
        *,
        for_update: bool = False,
    ) -> StoreSettingsModel | None: ...

    async def get_or_create_store_settings_for_update(self) -> StoreSettingsModel: ...


class SqlAlchemyPricingVatRepository:
    """Async SQLAlchemy repository for pricing_vat entities (never owns commits)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_tax_categories(self, *, active_only: bool = False) -> list[TaxCategoryModel]:
        stmt = select(TaxCategoryModel)
        if active_only:
            stmt = stmt.where(TaxCategoryModel.is_active.is_(True))
        stmt = stmt.order_by(TaxCategoryModel.rate.asc(), TaxCategoryModel.code.asc())
        return list((await self._session.scalars(stmt)).all())

    async def get_tax_category_by_id(
        self,
        tax_category_id: UUID,
        *,
        for_update: bool = False,
    ) -> TaxCategoryModel | None:
        stmt = select(TaxCategoryModel).where(TaxCategoryModel.id == tax_category_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = False,
    ) -> TaxCategoryModel | None:
        stmt = select(TaxCategoryModel).where(TaxCategoryModel.code == code)
        if active_only:
            stmt = stmt.where(TaxCategoryModel.is_active.is_(True))
        return (await self._session.scalars(stmt)).first()

    async def add_tax_category(self, category: TaxCategoryModel) -> TaxCategoryModel:
        self._session.add(category)
        await self._session.flush()
        return category

    async def get_product_with_inventory_for_update(
        self,
        product_id: UUID,
    ) -> tuple[ProductModel, InventoryItemModel] | None:
        stmt = (
            select(ProductModel, InventoryItemModel)
            .join(InventoryItemModel, InventoryItemModel.product_id == ProductModel.id)
            .where(ProductModel.id == product_id)
            .with_for_update(of=ProductModel)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1]

    async def get_store_settings(
        self,
        *,
        for_update: bool = False,
    ) -> StoreSettingsModel | None:
        stmt = select(StoreSettingsModel).where(StoreSettingsModel.id == 1)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_or_create_store_settings_for_update(self) -> StoreSettingsModel:
        insert_stmt = (
            pg_insert(StoreSettingsModel)
            .values(id=1, store_name="Grocery Store")
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await self._session.execute(insert_stmt)
        settings = await self.get_store_settings(for_update=True)
        if settings is None:
            raise RuntimeError("Failed to initialize singleton store_settings row.")
        return settings
