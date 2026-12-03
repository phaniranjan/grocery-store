from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import ProductModel
from app.modules.inventory.models import (
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class InventoryRepository(Protocol):
    """Persistence contract for inventory balances and movement history (never commits)."""

    async def list_inventory_items(
        self,
        *,
        q: str | None,
        low_stock_only: bool,
        out_of_stock_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[InventoryItemModel, ProductModel]], int]: ...

    async def get_inventory_with_product(
        self,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[InventoryItemModel, ProductModel] | None: ...

    async def get_products_by_skus(self, skus: list[str]) -> dict[str, ProductModel]: ...

    async def lock_inventory_items_ordered(
        self,
        product_ids: list[UUID],
    ) -> dict[UUID, InventoryItemModel]: ...

    async def add_movement(self, movement: InventoryMovementModel) -> InventoryMovementModel: ...

    async def list_movements(
        self,
        product_id: UUID,
        *,
        reason: InventoryMovementReason | None,
        limit: int,
        offset: int,
    ) -> tuple[list[InventoryMovementModel], int]: ...


class SqlAlchemyInventoryRepository:
    """Async SQLAlchemy repository for inventory_items and inventory_movements."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_inventory_items(
        self,
        *,
        q: str | None,
        low_stock_only: bool,
        out_of_stock_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[InventoryItemModel, ProductModel]], int]:
        available_expr = InventoryItemModel.on_hand_qty - InventoryItemModel.reserved_qty
        filters: list[ColumnElement[bool]] = []

        cleaned_q = q.strip() if q else ""
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    ProductModel.sku.ilike(pattern, escape="\\"),
                    ProductModel.name.ilike(pattern, escape="\\"),
                    ProductModel.barcode.ilike(pattern, escape="\\"),
                )
            )
        if low_stock_only:
            filters.append(available_expr <= InventoryItemModel.low_stock_threshold)
        if out_of_stock_only:
            filters.append(available_expr <= 0)

        count_stmt = (
            select(func.count())
            .select_from(InventoryItemModel)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .where(*filters)
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        rows_stmt = (
            select(InventoryItemModel, ProductModel)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .where(*filters)
            .order_by(ProductModel.name.asc(), ProductModel.sku.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(rows_stmt)).all()
        return [(row[0], row[1]) for row in rows], total

    async def get_inventory_with_product(
        self,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[InventoryItemModel, ProductModel] | None:
        stmt = (
            select(InventoryItemModel, ProductModel)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .where(InventoryItemModel.product_id == product_id)
        )
        if for_update:
            stmt = stmt.with_for_update(of=InventoryItemModel)

        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1]

    async def get_products_by_skus(self, skus: list[str]) -> dict[str, ProductModel]:
        if not skus:
            return {}
        stmt = select(ProductModel).where(ProductModel.sku.in_(skus))
        products = (await self._session.scalars(stmt)).all()
        return {product.sku: product for product in products}

    async def lock_inventory_items_ordered(
        self,
        product_ids: list[UUID],
    ) -> dict[UUID, InventoryItemModel]:
        ordered_ids = sorted(set(product_ids))
        if not ordered_ids:
            return {}
        stmt = (
            select(InventoryItemModel)
            .where(InventoryItemModel.product_id.in_(ordered_ids))
            .order_by(InventoryItemModel.product_id.asc())
            .with_for_update()
        )
        items = (await self._session.scalars(stmt)).all()
        return {item.product_id: item for item in items}

    async def add_movement(self, movement: InventoryMovementModel) -> InventoryMovementModel:
        self._session.add(movement)
        await self._session.flush()
        return movement

    async def list_movements(
        self,
        product_id: UUID,
        *,
        reason: InventoryMovementReason | None,
        limit: int,
        offset: int,
    ) -> tuple[list[InventoryMovementModel], int]:
        filters: list[ColumnElement[bool]] = [InventoryMovementModel.product_id == product_id]
        if reason is not None:
            filters.append(InventoryMovementModel.reason == reason.value)

        count_stmt = select(func.count()).select_from(InventoryMovementModel).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        rows_stmt = (
            select(InventoryMovementModel)
            .where(*filters)
            .order_by(
                InventoryMovementModel.created_at.desc(),
                InventoryMovementModel.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.scalars(rows_stmt)).all())
        return rows, total
