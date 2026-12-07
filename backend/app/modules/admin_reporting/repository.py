from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, Integer, Numeric, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import ZERO_EUR
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.inventory.repository import _escape_like
from app.modules.orders.models import OrderItemModel, OrderModel, OrderStatus
from app.modules.payments.models import PaymentModel, RefundModel, RefundStatus


@dataclass(frozen=True, slots=True)
class LowStockRowRecord:
    """Joined inventory + product + category row returned by low-stock queries."""

    product_id: UUID
    sku: str
    barcode: str | None
    product_name: str
    category_id: UUID
    category_name: str
    pricing_unit: PricingUnit
    unit_display_label: str
    is_active: bool
    on_hand_qty: Decimal
    reserved_qty: Decimal
    low_stock_threshold: Decimal
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class LowStockCountsRecord:
    """Store-wide low-stock and out-of-stock aggregate counts."""

    total_low_stock: int
    active_low_stock_count: int
    inactive_low_stock_count: int
    out_of_stock_count: int


@dataclass(frozen=True, slots=True)
class DailyOrderAggregateRecord:
    """Per-UTC-day settled order totals."""

    day: date
    order_count: int
    cancelled_order_count: int
    merchandise_gross_incl_vat: Decimal
    discount_total: Decimal
    delivery_fee_total: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    gross_sales_incl_vat: Decimal


@dataclass(frozen=True, slots=True)
class DailyRefundAggregateRecord:
    """Per-UTC-day succeeded refund totals."""

    day: date
    refund_count: int
    refunded_total: Decimal


@dataclass(frozen=True, slots=True)
class VatMerchandiseAggregateRecord:
    """Merchandise line totals grouped by snapshotted tax category code and VAT rate."""

    tax_category_code: str
    vat_rate: Decimal
    order_count: int
    line_count: int
    gross_incl_vat: Decimal
    vat_amount: Decimal
    deposit_amount: Decimal


@dataclass(frozen=True, slots=True)
class VatOrderTotalsRecord:
    """Order-level settled totals (delivery fee, DRS, VAT, gross) in period."""

    settled_order_count: int
    cancelled_settled_order_count: int
    delivery_order_count: int
    drs_order_count: int
    delivery_fee_incl_vat: Decimal
    delivery_fee_vat: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    gross_orders_total: Decimal


class AdminReportingRepository(Protocol):
    """Read-only reporting persistence contract for low-stock, sales, and VAT summaries."""

    async def get_low_stock_counts(self) -> LowStockCountsRecord: ...

    async def list_low_stock_items(
        self,
        *,
        q: str | None,
        out_of_stock_only: bool,
        include_inactive: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[LowStockRowRecord], int]: ...

    async def list_daily_order_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyOrderAggregateRecord]: ...

    async def list_daily_refund_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyRefundAggregateRecord]: ...

    async def list_vat_merchandise_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[VatMerchandiseAggregateRecord]: ...

    async def get_vat_order_totals(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> VatOrderTotalsRecord: ...

    async def get_succeeded_refunds_total(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> Decimal: ...


class SqlAlchemyAdminReportingRepository:
    """Async SQLAlchemy reporting queries over inventory, orders, payments, and refunds."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_low_stock_counts(self) -> LowStockCountsRecord:
        available_expr = InventoryItemModel.on_hand_qty - InventoryItemModel.reserved_qty
        stmt = (
            select(
                cast(func.count(), Integer),
                cast(
                    func.coalesce(
                        func.sum(case((ProductModel.is_active.is_(True), 1), else_=0)),
                        0,
                    ),
                    Integer,
                ),
                cast(
                    func.coalesce(
                        func.sum(case((ProductModel.is_active.is_(False), 1), else_=0)),
                        0,
                    ),
                    Integer,
                ),
                cast(
                    func.coalesce(
                        func.sum(case((available_expr <= 0, 1), else_=0)),
                        0,
                    ),
                    Integer,
                ),
            )
            .select_from(InventoryItemModel)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .where(available_expr <= InventoryItemModel.low_stock_threshold)
        )
        row = (await self._session.execute(stmt)).one()
        return LowStockCountsRecord(
            total_low_stock=int(row[0] or 0),
            active_low_stock_count=int(row[1] or 0),
            inactive_low_stock_count=int(row[2] or 0),
            out_of_stock_count=int(row[3] or 0),
        )

    async def list_low_stock_items(
        self,
        *,
        q: str | None,
        out_of_stock_only: bool,
        include_inactive: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[LowStockRowRecord], int]:
        available_expr = InventoryItemModel.on_hand_qty - InventoryItemModel.reserved_qty
        shortfall_expr = InventoryItemModel.low_stock_threshold - available_expr
        filters: list[ColumnElement[bool]] = [
            available_expr <= InventoryItemModel.low_stock_threshold
        ]

        if not include_inactive:
            filters.append(ProductModel.is_active.is_(True))
        if out_of_stock_only:
            filters.append(available_expr <= 0)

        cleaned_q = q.strip() if q else ""
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    ProductModel.sku.ilike(pattern, escape="\\"),
                    ProductModel.name.ilike(pattern, escape="\\"),
                    ProductModel.barcode.ilike(pattern, escape="\\"),
                    CategoryModel.name.ilike(pattern, escape="\\"),
                )
            )

        count_stmt = (
            select(cast(func.count(), Integer))
            .select_from(InventoryItemModel)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .where(*filters)
        )
        total = int((await self._session.execute(count_stmt)).scalar_one() or 0)

        rows_stmt = (
            select(InventoryItemModel, ProductModel, CategoryModel.name)
            .join(ProductModel, InventoryItemModel.product_id == ProductModel.id)
            .join(CategoryModel, ProductModel.category_id == CategoryModel.id)
            .where(*filters)
            .order_by(
                available_expr.asc(),
                shortfall_expr.desc(),
                ProductModel.name.asc(),
                ProductModel.sku.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        raw_rows = (await self._session.execute(rows_stmt)).all()
        items = [
            LowStockRowRecord(
                product_id=prod.id,
                sku=prod.sku,
                barcode=prod.barcode,
                product_name=prod.name,
                category_id=prod.category_id,
                category_name=str(cat_name),
                pricing_unit=PricingUnit(prod.pricing_unit),
                unit_display_label=prod.unit_display_label,
                is_active=prod.is_active,
                on_hand_qty=inv.on_hand_qty,
                reserved_qty=inv.reserved_qty,
                low_stock_threshold=inv.low_stock_threshold,
                updated_at=inv.updated_at,
            )
            for inv, prod, cat_name in raw_rows
        ]
        return items, total

    async def list_daily_order_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyOrderAggregateRecord]:
        day_expr = func.date(func.timezone("UTC", OrderModel.created_at))
        stmt = (
            select(
                day_expr.label("day"),
                cast(func.count(OrderModel.id), Integer),
                cast(
                    func.coalesce(
                        func.sum(
                            case(
                                (OrderModel.status == OrderStatus.CANCELLED.value, 1),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                    Integer,
                ),
                cast(func.coalesce(func.sum(OrderModel.subtotal_incl_vat), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.discount_amount), 0), Numeric(12, 2)),
                cast(
                    func.coalesce(func.sum(OrderModel.delivery_fee_incl_vat), 0),
                    Numeric(12, 2),
                ),
                cast(func.coalesce(func.sum(OrderModel.deposit_total), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.vat_total), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.total_amount), 0), Numeric(12, 2)),
            )
            .select_from(OrderModel)
            .join(PaymentModel, PaymentModel.order_id == OrderModel.id)
            .where(
                PaymentModel.amount_captured > 0,
                OrderModel.created_at >= period_start,
                OrderModel.created_at < period_end,
            )
            .group_by(day_expr)
            .order_by(day_expr.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            DailyOrderAggregateRecord(
                day=row[0],
                order_count=int(row[1] or 0),
                cancelled_order_count=int(row[2] or 0),
                merchandise_gross_incl_vat=Decimal(row[3] or 0),
                discount_total=Decimal(row[4] or 0),
                delivery_fee_total=Decimal(row[5] or 0),
                deposit_total=Decimal(row[6] or 0),
                vat_total=Decimal(row[7] or 0),
                gross_sales_incl_vat=Decimal(row[8] or 0),
            )
            for row in rows
        ]

    async def list_daily_refund_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyRefundAggregateRecord]:
        day_expr = func.date(func.timezone("UTC", RefundModel.created_at))
        stmt = (
            select(
                day_expr.label("day"),
                cast(func.count(RefundModel.id), Integer),
                cast(func.coalesce(func.sum(RefundModel.amount), 0), Numeric(12, 2)),
            )
            .select_from(RefundModel)
            .where(
                RefundModel.status == RefundStatus.SUCCEEDED.value,
                RefundModel.created_at >= period_start,
                RefundModel.created_at < period_end,
            )
            .group_by(day_expr)
            .order_by(day_expr.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            DailyRefundAggregateRecord(
                day=row[0],
                refund_count=int(row[1] or 0),
                refunded_total=Decimal(row[2] or 0),
            )
            for row in rows
        ]

    async def list_vat_merchandise_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[VatMerchandiseAggregateRecord]:
        stmt = (
            select(
                OrderItemModel.tax_category_code_snapshot,
                OrderItemModel.vat_rate,
                cast(func.count(func.distinct(OrderItemModel.order_id)), Integer),
                cast(func.count(OrderItemModel.id), Integer),
                cast(
                    func.coalesce(
                        func.sum(OrderItemModel.line_total - OrderItemModel.deposit_amount),
                        0,
                    ),
                    Numeric(12, 2),
                ),
                cast(func.coalesce(func.sum(OrderItemModel.vat_amount), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderItemModel.deposit_amount), 0), Numeric(12, 2)),
            )
            .select_from(OrderItemModel)
            .join(OrderModel, OrderItemModel.order_id == OrderModel.id)
            .join(PaymentModel, PaymentModel.order_id == OrderModel.id)
            .where(
                PaymentModel.amount_captured > 0,
                OrderModel.created_at >= period_start,
                OrderModel.created_at < period_end,
            )
            .group_by(OrderItemModel.tax_category_code_snapshot, OrderItemModel.vat_rate)
            .order_by(
                OrderItemModel.vat_rate.desc(),
                OrderItemModel.tax_category_code_snapshot.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            VatMerchandiseAggregateRecord(
                tax_category_code=str(row[0]),
                vat_rate=Decimal(row[1]),
                order_count=int(row[2] or 0),
                line_count=int(row[3] or 0),
                gross_incl_vat=Decimal(row[4] or 0),
                vat_amount=Decimal(row[5] or 0),
                deposit_amount=Decimal(row[6] or 0),
            )
            for row in rows
        ]

    async def get_vat_order_totals(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> VatOrderTotalsRecord:
        stmt = (
            select(
                cast(func.count(OrderModel.id), Integer),
                cast(
                    func.coalesce(
                        func.sum(
                            case(
                                (OrderModel.status == OrderStatus.CANCELLED.value, 1),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                    Integer,
                ),
                cast(
                    func.coalesce(
                        func.sum(case((OrderModel.delivery_fee_incl_vat > 0, 1), else_=0)),
                        0,
                    ),
                    Integer,
                ),
                cast(
                    func.coalesce(
                        func.sum(case((OrderModel.deposit_total > 0, 1), else_=0)),
                        0,
                    ),
                    Integer,
                ),
                cast(
                    func.coalesce(func.sum(OrderModel.delivery_fee_incl_vat), 0),
                    Numeric(12, 2),
                ),
                cast(func.coalesce(func.sum(OrderModel.delivery_fee_vat), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.deposit_total), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.vat_total), 0), Numeric(12, 2)),
                cast(func.coalesce(func.sum(OrderModel.total_amount), 0), Numeric(12, 2)),
            )
            .select_from(OrderModel)
            .join(PaymentModel, PaymentModel.order_id == OrderModel.id)
            .where(
                PaymentModel.amount_captured > 0,
                OrderModel.created_at >= period_start,
                OrderModel.created_at < period_end,
            )
        )
        row = (await self._session.execute(stmt)).one()
        return VatOrderTotalsRecord(
            settled_order_count=int(row[0] or 0),
            cancelled_settled_order_count=int(row[1] or 0),
            delivery_order_count=int(row[2] or 0),
            drs_order_count=int(row[3] or 0),
            delivery_fee_incl_vat=Decimal(row[4] or 0),
            delivery_fee_vat=Decimal(row[5] or 0),
            deposit_total=Decimal(row[6] or 0),
            vat_total=Decimal(row[7] or 0),
            gross_orders_total=Decimal(row[8] or 0),
        )

    async def get_succeeded_refunds_total(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> Decimal:
        stmt = (
            select(cast(func.coalesce(func.sum(RefundModel.amount), 0), Numeric(12, 2)))
            .select_from(RefundModel)
            .where(
                RefundModel.status == RefundStatus.SUCCEEDED.value,
                RefundModel.created_at >= period_start,
                RefundModel.created_at < period_end,
            )
        )
        val = (await self._session.execute(stmt)).scalar_one()
        return Decimal(val) if val is not None else ZERO_EUR
