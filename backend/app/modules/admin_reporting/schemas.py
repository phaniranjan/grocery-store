from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel

from app.modules.catalogue.models import PricingUnit


class ReportOutputFormat(StrEnum):
    """Supported response output formats for downloadable reports."""

    JSON = "json"
    CSV = "csv"


class LowStockSummary(BaseModel):
    """Store-wide low-stock and out-of-stock replenishment counts."""

    total_low_stock: int
    active_low_stock_count: int
    inactive_low_stock_count: int
    out_of_stock_count: int


class LowStockReportItem(BaseModel):
    """Single SKU at or below its configured low_stock_threshold."""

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
    available_qty: Decimal
    low_stock_threshold: Decimal
    shortfall_qty: Decimal
    in_stock: bool
    updated_at: datetime


class LowStockReportResponse(BaseModel):
    """Paginated low-stock replenishment report."""

    items: list[LowStockReportItem]
    summary: LowStockSummary
    total: int
    limit: int
    offset: int


class DailySalesRow(BaseModel):
    """Single UTC calendar day sales, discounts, VAT, DRS, and refunds aggregate."""

    date: date
    order_count: int
    cancelled_order_count: int
    merchandise_gross_incl_vat: Decimal
    discount_total: Decimal
    delivery_fee_total: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    gross_sales_incl_vat: Decimal
    refund_count: int
    refunded_total: Decimal
    net_sales_incl_vat: Decimal


class DailySalesTotals(BaseModel):
    """Period totals across the selected daily-sales date window."""

    order_count: int
    cancelled_order_count: int
    merchandise_gross_incl_vat: Decimal
    discount_total: Decimal
    delivery_fee_total: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    gross_sales_incl_vat: Decimal
    refund_count: int
    refunded_total: Decimal
    net_sales_incl_vat: Decimal


class DailySalesReportResponse(BaseModel):
    """Daily sales & refund performance summary for store managers."""

    date_from: date
    date_to: date
    timezone: str = "UTC"
    rows: list[DailySalesRow]
    totals: DailySalesTotals


class VatBucketReportRow(BaseModel):
    """Irish VAT or DRS summary line aggregated across settled orders."""

    bucket_code: str
    bucket_label: str
    vat_rate: Decimal | None
    order_count: int
    line_count: int
    net_excl_vat: Decimal
    vat_amount: Decimal
    gross_incl_vat: Decimal


class VatSummaryTotals(BaseModel):
    """Period totals reconciling order items, delivery fee VAT, DRS, and refunds."""

    settled_order_count: int
    cancelled_settled_order_count: int
    merchandise_net_incl_vat: Decimal
    delivery_fee_incl_vat: Decimal
    drs_deposit_total: Decimal
    net_excl_vat_total: Decimal
    vat_total: Decimal
    gross_orders_total: Decimal
    refunded_total: Decimal
    net_settled_after_refunds: Decimal


class VatSummaryReportResponse(BaseModel):
    """Irish VAT and Re-turn DRS breakdown report for a UTC date window."""

    date_from: date
    date_to: date
    timezone: str = "UTC"
    buckets: list[VatBucketReportRow]
    totals: VatSummaryTotals
