from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.cart.models import CartItemModel, CartModel
from app.modules.catalogue.models import CategoryModel, ProductModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import StoreSettingsModel, TaxCategoryModel

ProductBundle = tuple[ProductModel, CategoryModel, TaxCategoryModel, InventoryItemModel]
HydratedCartRow = tuple[
    CartItemModel,
    ProductModel,
    CategoryModel,
    TaxCategoryModel,
    InventoryItemModel,
]


class CartRepository(Protocol):
    """Persistence contract for customer carts and live product/inventory hydration."""

    async def get_customer_profile_by_user_id(
        self, user_id: UUID
    ) -> CustomerProfileModel | None: ...

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None: ...

    async def get_or_create_cart_for_update(
        self,
        customer_id: UUID,
        *,
        updated_at: datetime,
    ) -> CartModel: ...

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]: ...

    async def get_cart_item(
        self,
        cart_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartItemModel | None: ...

    async def add_cart_item(self, item: CartItemModel) -> CartItemModel: ...

    async def delete_cart_item(self, item: CartItemModel) -> None: ...

    async def clear_cart_items(self, cart_id: UUID) -> int: ...

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None: ...

    async def get_product_bundles(
        self, product_ids: Sequence[UUID]
    ) -> dict[UUID, ProductBundle]: ...

    async def get_store_settings(self) -> StoreSettingsModel | None: ...

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None: ...


class SqlAlchemyCartRepository:
    """Async SQLAlchemy repository for carts and hydrated cart items (never owns commits)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None:
        stmt = select(CartModel).where(CartModel.customer_id == customer_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_or_create_cart_for_update(
        self,
        customer_id: UUID,
        *,
        updated_at: datetime,
    ) -> CartModel:
        insert_stmt = (
            pg_insert(CartModel)
            .values(customer_id=customer_id, updated_at=updated_at)
            .on_conflict_do_nothing(index_elements=["customer_id"])
        )
        await self._session.execute(insert_stmt)
        cart = await self.get_cart_by_customer_id(customer_id, for_update=True)
        assert cart is not None
        return cart

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]:
        stmt = (
            select(
                CartItemModel,
                ProductModel,
                CategoryModel,
                TaxCategoryModel,
                InventoryItemModel,
            )
            .join(ProductModel, CartItemModel.product_id == ProductModel.id)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(CartItemModel.cart_id == cart_id)
            .order_by(
                CartItemModel.created_at.asc(),
                ProductModel.name.asc(),
                CartItemModel.id.asc(),
            )
        )
        if for_update:
            stmt = stmt.with_for_update(of=CartItemModel)
        rows = (await self._session.execute(stmt)).all()
        return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    async def get_cart_item(
        self,
        cart_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartItemModel | None:
        stmt = select(CartItemModel).where(
            CartItemModel.cart_id == cart_id,
            CartItemModel.product_id == product_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def add_cart_item(self, item: CartItemModel) -> CartItemModel:
        self._session.add(item)
        await self._session.flush()
        return item

    async def delete_cart_item(self, item: CartItemModel) -> None:
        await self._session.delete(item)
        await self._session.flush()

    async def clear_cart_items(self, cart_id: UUID) -> int:
        stmt = delete(CartItemModel).where(CartItemModel.cart_id == cart_id)
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None:
        stmt = (
            select(ProductModel, CategoryModel, TaxCategoryModel, InventoryItemModel)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(ProductModel.id == product_id)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1], row[2], row[3]

    async def get_product_bundles(self, product_ids: Sequence[UUID]) -> dict[UUID, ProductBundle]:
        unique_ids = list(dict.fromkeys(product_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(ProductModel, CategoryModel, TaxCategoryModel, InventoryItemModel)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .join(TaxCategoryModel, ProductModel.tax_category_id == TaxCategoryModel.id)
            .join(InventoryItemModel, ProductModel.id == InventoryItemModel.product_id)
            .where(ProductModel.id.in_(unique_ids))
        )
        rows = (await self._session.execute(stmt)).all()
        return {row[0].id: (row[0], row[1], row[2], row[3]) for row in rows}

    async def get_store_settings(self) -> StoreSettingsModel | None:
        stmt = select(StoreSettingsModel).where(StoreSettingsModel.id == 1)
        return (await self._session.scalars(stmt)).first()

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None:
        stmt = select(TaxCategoryModel).where(TaxCategoryModel.code == code)
        if active_only:
            stmt = stmt.where(TaxCategoryModel.is_active.is_(True))
        return (await self._session.scalars(stmt)).first()
