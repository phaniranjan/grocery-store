from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.catalogue.models import PricingUnit
from app.modules.purchasing.models import PurchaseOrderStatus


class SupplierCreateRequest(BaseModel):
    """Request payload for creating a grocery supplier."""

    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=160)
    contact_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    lead_time_days: int = Field(default=2, ge=0, le=365)
    is_active: bool = True
    notes: str | None = Field(default=None, max_length=500)


class SupplierUpdateRequest(BaseModel):
    """Partial update payload for a supplier record."""

    name: str | None = Field(default=None, min_length=2, max_length=160)
    contact_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    lead_time_days: int | None = Field(default=None, ge=0, le=365)
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=500)


class SupplierProductUpsertRequest(BaseModel):
    """Upsert supplier-specific SKU, unit cost, and MOQ/case sizing for a product."""

    product_id: UUID
    supplier_sku: str | None = Field(default=None, max_length=64)
    unit_cost_excl_vat: Decimal = Field(ge=Decimal("0.00"), max_digits=12, decimal_places=2)
    min_order_qty: Decimal = Field(default=Decimal("1.000"), gt=Decimal("0"), max_digits=10)
    case_size: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=10)
    is_preferred: bool = False
    is_active: bool = True


class SupplierProductResponse(BaseModel):
    """Supplier-product sourcing row enriched with live product and stock visibility."""

    id: UUID
    supplier_id: UUID
    product_id: UUID
    sku: str
    product_name: str
    pricing_unit: PricingUnit
    unit_display_label: str
    is_product_active: bool
    available_qty: Decimal
    low_stock_threshold: Decimal
    supplier_sku: str | None
    unit_cost_excl_vat: Decimal
    min_order_qty: Decimal
    case_size: Decimal | None
    is_preferred: bool
    is_active: bool
    updated_at: datetime


class SupplierSummaryResponse(BaseModel):
    """Supplier list item with mapped product and open PO counts."""

    id: UUID
    code: str
    name: str
    contact_name: str | None
    email: str | None
    phone: str | None
    lead_time_days: int
    is_active: bool
    notes: str | None
    mapped_product_count: int
    open_po_count: int
    created_at: datetime
    updated_at: datetime


class SupplierDetailResponse(SupplierSummaryResponse):
    """Detailed supplier record with sourced products."""

    products: list[SupplierProductResponse]


class SupplierListResponse(BaseModel):
    """Paginated supplier directory response."""

    items: list[SupplierSummaryResponse]
    total: int
    limit: int
    offset: int


class PurchaseOrderLineInput(BaseModel):
    """Input line when creating or updating a DRAFT purchase order."""

    product_id: UUID
    ordered_qty: Decimal = Field(gt=Decimal("0"), max_digits=10)
    unit_cost_excl_vat_override: Decimal | None = Field(
        default=None,
        ge=Decimal("0.00"),
        max_digits=12,
        decimal_places=2,
    )


class PurchaseOrderCreateRequest(BaseModel):
    """Request to create a DRAFT purchase order for a supplier."""

    supplier_id: UUID
    expected_delivery_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=500)
    items: list[PurchaseOrderLineInput] = Field(min_length=1, max_length=250)


class PurchaseOrderUpdateRequest(BaseModel):
    """Update a DRAFT purchase order header and/or replace its line items."""

    expected_delivery_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=500)
    items: list[PurchaseOrderLineInput] | None = Field(default=None, min_length=1, max_length=250)


class DraftPurchaseOrderFromLowStockItemInput(BaseModel):
    """Optional explicit quantity override when drafting a PO from low-stock items."""

    product_id: UUID
    ordered_qty: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=10)


class DraftPurchaseOrderFromLowStockRequest(BaseModel):
    """Generate a DRAFT purchase order (requiring explicit manager review) from low stock."""

    supplier_id: UUID
    expected_delivery_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=500)
    items: list[DraftPurchaseOrderFromLowStockItemInput] | None = Field(
        default=None, max_length=250
    )


class PurchaseOrderCancelRequest(BaseModel):
    """Cancellation payload for an unreceived DRAFT or SUBMITTED purchase order."""

    reason: str = Field(min_length=3, max_length=300)


class PurchaseOrderCloseShortRequest(BaseModel):
    """Explicit manager closure of remaining outstanding quantities on a partial PO."""

    reason: str = Field(min_length=3, max_length=300)


class GoodsReceiptLineInput(BaseModel):
    """Received physical outcome counts per purchase order line."""

    purchase_order_item_id: UUID
    accepted_qty: Decimal = Field(default=Decimal("0.000"), ge=Decimal("0"), max_digits=10)
    damaged_qty: Decimal = Field(default=Decimal("0.000"), ge=Decimal("0"), max_digits=10)
    rejected_qty: Decimal = Field(default=Decimal("0.000"), ge=Decimal("0"), max_digits=10)
    note: str | None = Field(default=None, max_length=300)


class GoodsReceiptCreateRequest(BaseModel):
    """Idempotent goods receipt payload against a SUBMITTED or PARTIALLY_RECEIVED PO."""

    notes: str | None = Field(default=None, max_length=500)
    items: list[GoodsReceiptLineInput] = Field(min_length=1, max_length=250)


class PurchaseOrderItemResponse(BaseModel):
    """PO line item showing cost snapshot and ordered/accepted/damaged/rejected/outstanding qtys."""

    id: UUID
    product_id: UUID
    sku_snapshot: str
    product_name_snapshot: str
    pricing_unit_snapshot: PricingUnit
    unit_display_label_snapshot: str
    supplier_sku_snapshot: str | None
    unit_cost_excl_vat_snapshot: Decimal
    ordered_qty: Decimal
    accepted_qty: Decimal
    damaged_qty: Decimal
    rejected_qty: Decimal
    short_closed_qty: Decimal
    outstanding_qty: Decimal
    line_ordered_cost_excl_vat: Decimal
    line_accepted_cost_excl_vat: Decimal


class GoodsReceiptItemResponse(BaseModel):
    """Per-line outcome inside a recorded goods receipt."""

    id: UUID
    purchase_order_item_id: UUID
    product_id: UUID
    sku_snapshot: str
    product_name_snapshot: str
    accepted_qty: Decimal
    damaged_qty: Decimal
    rejected_qty: Decimal
    note: str | None


class GoodsReceiptResponse(BaseModel):
    """Immutable goods receipt note (GRN) with item counts and actor identity."""

    id: UUID
    receipt_number: str
    purchase_order_id: UUID
    received_by_user_id: UUID
    received_by_email: str | None
    notes: str | None
    received_at: datetime
    items: list[GoodsReceiptItemResponse]


class PurchaseOrderSummaryResponse(BaseModel):
    """Purchase order summary row for manager listing and status tracking."""

    id: UUID
    po_number: str
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    status: PurchaseOrderStatus
    expected_delivery_at: datetime | None
    line_count: int
    total_ordered_qty: Decimal
    total_accepted_qty: Decimal
    total_damaged_qty: Decimal
    total_rejected_qty: Decimal
    total_short_closed_qty: Decimal
    total_outstanding_qty: Decimal
    total_ordered_cost_excl_vat: Decimal
    total_accepted_cost_excl_vat: Decimal
    submitted_at: datetime | None
    received_at: datetime | None
    closed_short_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PurchaseOrderDetailResponse(PurchaseOrderSummaryResponse):
    """Complete purchase order dossier with costed lines and goods receipts."""

    notes: str | None
    created_by_user_id: UUID
    submitted_by_user_id: UUID | None
    cancelled_by_user_id: UUID | None
    cancelled_at: datetime | None
    cancellation_reason: str | None
    closed_short_by_user_id: UUID | None
    closed_short_by_email: str | None
    closed_short_reason: str | None
    version: int
    items: list[PurchaseOrderItemResponse]
    receipts: list[GoodsReceiptResponse]


class PurchaseOrderListResponse(BaseModel):
    """Paginated purchase order list."""

    items: list[PurchaseOrderSummaryResponse]
    total: int
    limit: int
    offset: int


class GoodsReceiptResultResponse(BaseModel):
    """Outcome of a goods receipt call including replay indicator and updated PO."""

    replayed: bool
    receipt: GoodsReceiptResponse
    purchase_order: PurchaseOrderDetailResponse
