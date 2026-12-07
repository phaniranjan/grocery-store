from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import UserModel
from app.modules.catalogue.models import ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.purchasing.models import (
    GoodsReceiptItemModel,
    GoodsReceiptModel,
    PurchaseOrderItemModel,
    PurchaseOrderModel,
    PurchaseOrderStatus,
    SupplierModel,
    SupplierProductModel,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True, slots=True)
class SupplierAggregatesRecord:
    supplier: SupplierModel
    mapped_product_count: int
    open_po_count: int


@dataclass(frozen=True, slots=True)
class SupplierProductJoinedRecord:
    mapping: SupplierProductModel
    product: ProductModel
    inventory: InventoryItemModel | None


@dataclass(frozen=True, slots=True)
class PurchaseOrderSummaryRecord:
    po: PurchaseOrderModel
    supplier_code: str
    supplier_name: str
    line_count: int
    total_ordered_qty: Decimal
    total_accepted_qty: Decimal
    total_damaged_qty: Decimal
    total_rejected_qty: Decimal
    total_short_closed_qty: Decimal
    total_outstanding_qty: Decimal
    total_ordered_cost_excl_vat: Decimal
    total_accepted_cost_excl_vat: Decimal


class PurchasingRepository(Protocol):
    """Persistence boundary for suppliers, supplier products, POs, and goods receipts."""

    async def list_suppliers(
        self,
        *,
        q: str | None,
        active_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[SupplierAggregatesRecord], int]: ...

    async def get_supplier(
        self,
        supplier_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierModel | None: ...

    async def get_supplier_by_code(self, code: str) -> SupplierModel | None: ...

    async def add_supplier(self, supplier: SupplierModel) -> SupplierModel: ...

    async def get_supplier_counts(self, supplier_id: UUID) -> tuple[int, int]: ...

    async def list_supplier_products(
        self,
        supplier_id: UUID,
    ) -> list[SupplierProductJoinedRecord]: ...

    async def get_supplier_product(
        self,
        supplier_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierProductModel | None: ...

    async def list_supplier_products_by_ids(
        self,
        supplier_id: UUID,
        product_ids: list[UUID],
    ) -> dict[UUID, SupplierProductModel]: ...

    async def add_supplier_product(
        self,
        mapping: SupplierProductModel,
    ) -> SupplierProductModel: ...

    async def delete_supplier_product(self, supplier_id: UUID, product_id: UUID) -> bool: ...

    async def list_products_by_ids(self, product_ids: list[UUID]) -> dict[UUID, ProductModel]: ...

    async def list_low_stock_supplier_candidates(
        self,
        supplier_id: UUID,
        *,
        product_ids: list[UUID] | None,
    ) -> list[SupplierProductJoinedRecord]: ...

    async def list_purchase_orders(
        self,
        *,
        status_filter: PurchaseOrderStatus | None,
        supplier_id: UUID | None,
        q: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[PurchaseOrderSummaryRecord], int]: ...

    async def get_purchase_order(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> PurchaseOrderModel | None: ...

    async def add_purchase_order(self, po: PurchaseOrderModel) -> PurchaseOrderModel: ...

    async def list_purchase_order_items(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[PurchaseOrderItemModel]: ...

    async def add_purchase_order_item(
        self,
        item: PurchaseOrderItemModel,
    ) -> PurchaseOrderItemModel: ...

    async def delete_purchase_order_items(self, po_id: UUID) -> None: ...

    async def get_receipt_by_idempotency(
        self,
        po_id: UUID,
        idempotency_key: str,
    ) -> GoodsReceiptModel | None: ...

    async def add_goods_receipt(self, receipt: GoodsReceiptModel) -> GoodsReceiptModel: ...

    async def add_goods_receipt_item(
        self,
        item: GoodsReceiptItemModel,
    ) -> GoodsReceiptItemModel: ...

    async def list_receipts_for_po(
        self,
        po_id: UUID,
    ) -> list[tuple[GoodsReceiptModel, str | None]]: ...

    async def list_receipt_items_for_po(
        self,
        receipt_ids: list[UUID],
    ) -> list[GoodsReceiptItemModel]: ...

    async def get_user_emails(self, user_ids: list[UUID]) -> dict[UUID, str]: ...


class SqlAlchemyPurchasingRepository:
    """Async SQLAlchemy repository for procurement and goods receiving."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_suppliers(
        self,
        *,
        q: str | None,
        active_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[SupplierAggregatesRecord], int]:
        filters: list[ColumnElement[bool]] = []
        cleaned_q = q.strip() if q else ""
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    SupplierModel.code.ilike(pattern, escape="\\"),
                    SupplierModel.name.ilike(pattern, escape="\\"),
                    SupplierModel.contact_name.ilike(pattern, escape="\\"),
                )
            )
        if active_only:
            filters.append(SupplierModel.is_active.is_(True))

        count_stmt = select(func.count()).select_from(SupplierModel).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        product_counts_sq = (
            select(
                SupplierProductModel.supplier_id.label("supplier_id"),
                func.count(SupplierProductModel.id).label("mapped_count"),
            )
            .where(SupplierProductModel.is_active.is_(True))
            .group_by(SupplierProductModel.supplier_id)
            .subquery()
        )
        open_po_sq = (
            select(
                PurchaseOrderModel.supplier_id.label("supplier_id"),
                func.count(PurchaseOrderModel.id).label("open_count"),
            )
            .where(
                PurchaseOrderModel.status.in_(
                    (
                        PurchaseOrderStatus.DRAFT.value,
                        PurchaseOrderStatus.SUBMITTED.value,
                        PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                    )
                )
            )
            .group_by(PurchaseOrderModel.supplier_id)
            .subquery()
        )

        stmt = (
            select(
                SupplierModel,
                func.coalesce(product_counts_sq.c.mapped_count, 0),
                func.coalesce(open_po_sq.c.open_count, 0),
            )
            .outerjoin(product_counts_sq, product_counts_sq.c.supplier_id == SupplierModel.id)
            .outerjoin(open_po_sq, open_po_sq.c.supplier_id == SupplierModel.id)
            .where(*filters)
            .order_by(SupplierModel.is_active.desc(), SupplierModel.name.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        records = [
            SupplierAggregatesRecord(
                supplier=supplier,
                mapped_product_count=int(mapped_count),
                open_po_count=int(open_count),
            )
            for supplier, mapped_count, open_count in rows
        ]
        return records, total

    async def get_supplier(
        self,
        supplier_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierModel | None:
        stmt = select(SupplierModel).where(SupplierModel.id == supplier_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_supplier_by_code(self, code: str) -> SupplierModel | None:
        stmt = select(SupplierModel).where(func.upper(SupplierModel.code) == code.upper())
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_supplier(self, supplier: SupplierModel) -> SupplierModel:
        self._session.add(supplier)
        await self._session.flush()
        return supplier

    async def get_supplier_counts(self, supplier_id: UUID) -> tuple[int, int]:
        mapped_stmt = (
            select(func.count())
            .select_from(SupplierProductModel)
            .where(
                SupplierProductModel.supplier_id == supplier_id,
                SupplierProductModel.is_active.is_(True),
            )
        )
        open_po_stmt = (
            select(func.count())
            .select_from(PurchaseOrderModel)
            .where(
                PurchaseOrderModel.supplier_id == supplier_id,
                PurchaseOrderModel.status.in_(
                    (
                        PurchaseOrderStatus.DRAFT.value,
                        PurchaseOrderStatus.SUBMITTED.value,
                        PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                    )
                ),
            )
        )
        mapped = int((await self._session.execute(mapped_stmt)).scalar_one())
        open_po = int((await self._session.execute(open_po_stmt)).scalar_one())
        return mapped, open_po

    async def list_supplier_products(
        self,
        supplier_id: UUID,
    ) -> list[SupplierProductJoinedRecord]:
        stmt = (
            select(SupplierProductModel, ProductModel, InventoryItemModel)
            .join(ProductModel, SupplierProductModel.product_id == ProductModel.id)
            .outerjoin(InventoryItemModel, InventoryItemModel.product_id == ProductModel.id)
            .where(SupplierProductModel.supplier_id == supplier_id)
            .order_by(
                SupplierProductModel.is_active.desc(),
                SupplierProductModel.is_preferred.desc(),
                ProductModel.name.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            SupplierProductJoinedRecord(mapping=mapping, product=product, inventory=inventory)
            for mapping, product, inventory in rows
        ]

    async def get_supplier_product(
        self,
        supplier_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierProductModel | None:
        stmt = select(SupplierProductModel).where(
            SupplierProductModel.supplier_id == supplier_id,
            SupplierProductModel.product_id == product_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_supplier_products_by_ids(
        self,
        supplier_id: UUID,
        product_ids: list[UUID],
    ) -> dict[UUID, SupplierProductModel]:
        if not product_ids:
            return {}
        stmt = select(SupplierProductModel).where(
            SupplierProductModel.supplier_id == supplier_id,
            SupplierProductModel.product_id.in_(product_ids),
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return {row.product_id: row for row in rows}

    async def add_supplier_product(
        self,
        mapping: SupplierProductModel,
    ) -> SupplierProductModel:
        self._session.add(mapping)
        await self._session.flush()
        return mapping

    async def delete_supplier_product(self, supplier_id: UUID, product_id: UUID) -> bool:
        result = await self._session.execute(
            delete(SupplierProductModel).where(
                SupplierProductModel.supplier_id == supplier_id,
                SupplierProductModel.product_id == product_id,
            )
        )
        return (getattr(result, "rowcount", 0) or 0) > 0

    async def list_products_by_ids(self, product_ids: list[UUID]) -> dict[UUID, ProductModel]:
        if not product_ids:
            return {}
        stmt = select(ProductModel).where(ProductModel.id.in_(product_ids))
        rows = (await self._session.execute(stmt)).scalars().all()
        return {row.id: row for row in rows}

    async def list_low_stock_supplier_candidates(
        self,
        supplier_id: UUID,
        *,
        product_ids: list[UUID] | None,
    ) -> list[SupplierProductJoinedRecord]:
        available_expr = InventoryItemModel.on_hand_qty - InventoryItemModel.reserved_qty
        filters: list[ColumnElement[bool]] = [
            SupplierProductModel.supplier_id == supplier_id,
            SupplierProductModel.is_active.is_(True),
            ProductModel.is_active.is_(True),
        ]
        if product_ids:
            filters.append(SupplierProductModel.product_id.in_(product_ids))
        else:
            filters.append(available_expr <= InventoryItemModel.low_stock_threshold)

        stmt = (
            select(SupplierProductModel, ProductModel, InventoryItemModel)
            .join(ProductModel, SupplierProductModel.product_id == ProductModel.id)
            .join(InventoryItemModel, InventoryItemModel.product_id == ProductModel.id)
            .where(*filters)
            .order_by(available_expr.asc(), ProductModel.sku.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            SupplierProductJoinedRecord(mapping=mapping, product=product, inventory=inventory)
            for mapping, product, inventory in rows
        ]

    async def list_purchase_orders(
        self,
        *,
        status_filter: PurchaseOrderStatus | None,
        supplier_id: UUID | None,
        q: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[PurchaseOrderSummaryRecord], int]:
        filters: list[ColumnElement[bool]] = []
        if status_filter is not None:
            filters.append(PurchaseOrderModel.status == status_filter.value)
        if supplier_id is not None:
            filters.append(PurchaseOrderModel.supplier_id == supplier_id)
        cleaned_q = q.strip() if q else ""
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    PurchaseOrderModel.po_number.ilike(pattern, escape="\\"),
                    SupplierModel.code.ilike(pattern, escape="\\"),
                    SupplierModel.name.ilike(pattern, escape="\\"),
                )
            )

        count_stmt = (
            select(func.count())
            .select_from(PurchaseOrderModel)
            .join(SupplierModel, PurchaseOrderModel.supplier_id == SupplierModel.id)
            .where(*filters)
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        agg_sq = (
            select(
                PurchaseOrderItemModel.purchase_order_id.label("po_id"),
                func.count(PurchaseOrderItemModel.id).label("line_count"),
                func.coalesce(func.sum(PurchaseOrderItemModel.ordered_qty), 0).label("ordered_qty"),
                func.coalesce(func.sum(PurchaseOrderItemModel.accepted_qty), 0).label(
                    "accepted_qty"
                ),
                func.coalesce(func.sum(PurchaseOrderItemModel.damaged_qty), 0).label("damaged_qty"),
                func.coalesce(func.sum(PurchaseOrderItemModel.rejected_qty), 0).label(
                    "rejected_qty"
                ),
                func.coalesce(func.sum(PurchaseOrderItemModel.short_closed_qty), 0).label(
                    "short_closed_qty"
                ),
                func.coalesce(func.sum(PurchaseOrderItemModel.outstanding_qty), 0).label(
                    "outstanding_qty"
                ),
                func.coalesce(
                    func.sum(
                        PurchaseOrderItemModel.ordered_qty
                        * PurchaseOrderItemModel.unit_cost_excl_vat_snapshot
                    ),
                    0,
                ).label("ordered_cost"),
                func.coalesce(
                    func.sum(
                        PurchaseOrderItemModel.accepted_qty
                        * PurchaseOrderItemModel.unit_cost_excl_vat_snapshot
                    ),
                    0,
                ).label("accepted_cost"),
            )
            .group_by(PurchaseOrderItemModel.purchase_order_id)
            .subquery()
        )

        stmt = (
            select(
                PurchaseOrderModel,
                SupplierModel.code,
                SupplierModel.name,
                func.coalesce(agg_sq.c.line_count, 0),
                func.coalesce(agg_sq.c.ordered_qty, 0),
                func.coalesce(agg_sq.c.accepted_qty, 0),
                func.coalesce(agg_sq.c.damaged_qty, 0),
                func.coalesce(agg_sq.c.rejected_qty, 0),
                func.coalesce(agg_sq.c.short_closed_qty, 0),
                func.coalesce(agg_sq.c.outstanding_qty, 0),
                func.coalesce(agg_sq.c.ordered_cost, 0),
                func.coalesce(agg_sq.c.accepted_cost, 0),
            )
            .join(SupplierModel, PurchaseOrderModel.supplier_id == SupplierModel.id)
            .outerjoin(agg_sq, agg_sq.c.po_id == PurchaseOrderModel.id)
            .where(*filters)
            .order_by(PurchaseOrderModel.created_at.desc(), PurchaseOrderModel.po_number.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            PurchaseOrderSummaryRecord(
                po=po,
                supplier_code=s_code,
                supplier_name=s_name,
                line_count=int(line_count),
                total_ordered_qty=Decimal(ordered_qty),
                total_accepted_qty=Decimal(accepted_qty),
                total_damaged_qty=Decimal(damaged_qty),
                total_rejected_qty=Decimal(rejected_qty),
                total_short_closed_qty=Decimal(short_closed_qty),
                total_outstanding_qty=Decimal(outstanding_qty),
                total_ordered_cost_excl_vat=Decimal(ordered_cost),
                total_accepted_cost_excl_vat=Decimal(accepted_cost),
            )
            for (
                po,
                s_code,
                s_name,
                line_count,
                ordered_qty,
                accepted_qty,
                damaged_qty,
                rejected_qty,
                short_closed_qty,
                outstanding_qty,
                ordered_cost,
                accepted_cost,
            ) in rows
        ], total

    async def get_purchase_order(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> PurchaseOrderModel | None:
        stmt = select(PurchaseOrderModel).where(PurchaseOrderModel.id == po_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_purchase_order(self, po: PurchaseOrderModel) -> PurchaseOrderModel:
        self._session.add(po)
        await self._session.flush()
        return po

    async def list_purchase_order_items(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[PurchaseOrderItemModel]:
        stmt = (
            select(PurchaseOrderItemModel)
            .where(PurchaseOrderItemModel.purchase_order_id == po_id)
            .order_by(PurchaseOrderItemModel.product_id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self._session.execute(stmt)).scalars().all())

    async def add_purchase_order_item(
        self,
        item: PurchaseOrderItemModel,
    ) -> PurchaseOrderItemModel:
        self._session.add(item)
        await self._session.flush()
        return item

    async def delete_purchase_order_items(self, po_id: UUID) -> None:
        await self._session.execute(
            delete(PurchaseOrderItemModel).where(PurchaseOrderItemModel.purchase_order_id == po_id)
        )
        await self._session.flush()

    async def get_receipt_by_idempotency(
        self,
        po_id: UUID,
        idempotency_key: str,
    ) -> GoodsReceiptModel | None:
        stmt = select(GoodsReceiptModel).where(
            GoodsReceiptModel.purchase_order_id == po_id,
            GoodsReceiptModel.idempotency_key == idempotency_key,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_goods_receipt(self, receipt: GoodsReceiptModel) -> GoodsReceiptModel:
        self._session.add(receipt)
        await self._session.flush()
        return receipt

    async def add_goods_receipt_item(
        self,
        item: GoodsReceiptItemModel,
    ) -> GoodsReceiptItemModel:
        self._session.add(item)
        await self._session.flush()
        return item

    async def list_receipts_for_po(
        self,
        po_id: UUID,
    ) -> list[tuple[GoodsReceiptModel, str | None]]:
        stmt = (
            select(GoodsReceiptModel, UserModel.email)
            .outerjoin(UserModel, GoodsReceiptModel.received_by_user_id == UserModel.id)
            .where(GoodsReceiptModel.purchase_order_id == po_id)
            .order_by(GoodsReceiptModel.received_at.desc(), GoodsReceiptModel.id.desc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(receipt, email) for receipt, email in rows]

    async def list_receipt_items_for_po(
        self,
        receipt_ids: list[UUID],
    ) -> list[GoodsReceiptItemModel]:
        if not receipt_ids:
            return []
        stmt = (
            select(GoodsReceiptItemModel)
            .where(GoodsReceiptItemModel.goods_receipt_id.in_(receipt_ids))
            .order_by(GoodsReceiptItemModel.id.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_user_emails(self, user_ids: list[UUID]) -> dict[UUID, str]:
        if not user_ids:
            return {}
        stmt = select(UserModel.id, UserModel.email).where(UserModel.id.in_(user_ids))
        rows = (await self._session.execute(stmt)).all()
        return {uid: email for uid, email in rows}
