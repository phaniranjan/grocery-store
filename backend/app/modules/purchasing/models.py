from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.catalogue.models import PricingUnit


class PurchaseOrderStatus(StrEnum):
    """Lifecycle states for store purchase orders mapped to purchase_orders.status."""

    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
    RECEIVED = "RECEIVED"
    CANCELLED = "CANCELLED"


class SupplierModel(Base):
    """Grocery supplier master record mapped to the suppliers table."""

    __tablename__ = "suppliers"
    __table_args__ = (
        UniqueConstraint("code", name="uq_suppliers_code"),
        CheckConstraint("lead_time_days >= 0", name="lead_time_days"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None)
    lead_time_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default=text("2")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierProductModel(Base):
    """Supplier-product sourcing terms and reference cost mapped to supplier_products."""

    __tablename__ = "supplier_products"
    __table_args__ = (
        UniqueConstraint(
            "supplier_id",
            "product_id",
            name="uq_supplier_products_supplier_product",
        ),
        CheckConstraint("unit_cost_excl_vat >= 0", name="unit_cost_excl_vat"),
        CheckConstraint("min_order_qty > 0", name="min_order_qty"),
        CheckConstraint("case_size IS NULL OR case_size > 0", name="case_size"),
        Index("ix_supplier_products_product_id", "product_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    supplier_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("suppliers.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    supplier_sku: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    unit_cost_excl_vat: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    min_order_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("1.000"), server_default=text("1.000")
    )
    case_size: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True, default=None)
    is_preferred: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PurchaseOrderModel(Base):
    """Store purchase order header mapped to purchase_orders."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("po_number", name="uq_purchase_orders_po_number"),
        CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED')",
            name="status",
        ),
        Index("ix_purchase_orders_supplier_status", "supplier_id", "status"),
        Index("ix_purchase_orders_status_created", "status", text("created_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    po_number: Mapped[str] = mapped_column(String(32), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("suppliers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PurchaseOrderStatus.DRAFT.value,
        server_default=text("'DRAFT'"),
    )
    expected_delivery_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    created_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    submitted_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    cancelled_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    cancellation_reason: Mapped[str | None] = mapped_column(
        String(300), nullable=True, default=None
    )
    closed_short_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    closed_short_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    closed_short_reason: Mapped[str | None] = mapped_column(
        String(300), nullable=True, default=None
    )
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PurchaseOrderItemModel(Base):
    """Purchase order line item with snapshotted cost and explicit receipt tallies."""

    __tablename__ = "purchase_order_items"
    __table_args__ = (
        UniqueConstraint("purchase_order_id", "product_id", name="uq_po_items_po_product"),
        CheckConstraint("pricing_unit_snapshot IN ('UNIT', 'KG')", name="pricing_unit_snapshot"),
        CheckConstraint("unit_cost_excl_vat_snapshot >= 0", name="unit_cost_excl_vat_snapshot"),
        CheckConstraint("ordered_qty > 0", name="ordered_qty"),
        CheckConstraint("accepted_qty >= 0", name="accepted_qty"),
        CheckConstraint("damaged_qty >= 0", name="damaged_qty"),
        CheckConstraint("rejected_qty >= 0", name="rejected_qty"),
        CheckConstraint("short_closed_qty >= 0", name="short_closed_qty"),
        CheckConstraint("outstanding_qty >= 0", name="outstanding_qty"),
        CheckConstraint(
            "accepted_qty + short_closed_qty + outstanding_qty = ordered_qty",
            name="qty_balance",
        ),
        Index("ix_po_items_po_id", "purchase_order_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    purchase_order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sku_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    pricing_unit_snapshot: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PricingUnit.UNIT.value
    )
    unit_display_label_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    supplier_sku_snapshot: Mapped[str | None] = mapped_column(
        String(64), nullable=True, default=None
    )
    unit_cost_excl_vat_snapshot: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    accepted_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    damaged_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    rejected_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    short_closed_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    outstanding_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)


class GoodsReceiptModel(Base):
    """Idempotent goods receipt header mapped to goods_receipts."""

    __tablename__ = "goods_receipts"
    __table_args__ = (
        UniqueConstraint("receipt_number", name="uq_goods_receipts_receipt_number"),
        UniqueConstraint(
            "purchase_order_id",
            "idempotency_key",
            name="uq_goods_receipts_po_idempotency",
        ),
        Index("ix_goods_receipts_po_received", "purchase_order_id", text("received_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    receipt_number: Mapped[str] = mapped_column(String(32), nullable=False)
    purchase_order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    received_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GoodsReceiptItemModel(Base):
    """Per-product goods receipt quantities mapped to goods_receipt_items."""

    __tablename__ = "goods_receipt_items"
    __table_args__ = (
        UniqueConstraint(
            "goods_receipt_id",
            "purchase_order_item_id",
            name="uq_goods_receipt_items_receipt_po_item",
        ),
        CheckConstraint("accepted_qty >= 0", name="accepted_qty"),
        CheckConstraint("damaged_qty >= 0", name="damaged_qty"),
        CheckConstraint("rejected_qty >= 0", name="rejected_qty"),
        CheckConstraint("accepted_qty + damaged_qty + rejected_qty > 0", name="nonzero"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    goods_receipt_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("goods_receipts.id", ondelete="CASCADE"),
        nullable=False,
    )
    purchase_order_item_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_order_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    accepted_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    damaged_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    rejected_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    note: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
