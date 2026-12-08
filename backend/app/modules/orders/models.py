from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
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
from app.modules.customers.models import SubstitutionPreference


class OrderStatus(StrEnum):
    """Order aggregate finite-state-machine statuses mapped to orders.status."""

    PENDING_PAYMENT = "PENDING_PAYMENT"
    CONFIRMED = "CONFIRMED"
    PICKING = "PICKING"
    PACKED = "PACKED"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    READY_FOR_COLLECTION = "READY_FOR_COLLECTION"
    COLLECTED = "COLLECTED"
    CANCELLED = "CANCELLED"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"


class PickStatus(StrEnum):
    """Picker fulfilment state for individual order line items."""

    PENDING = "PENDING"
    PICKED = "PICKED"
    SUBSTITUTED = "SUBSTITUTED"
    OUT_OF_STOCK = "OUT_OF_STOCK"


class StockReservationStatus(StrEnum):
    """Reservation lifecycle statuses mapped to stock_reservations.status."""

    ACTIVE = "ACTIVE"
    COMMITTED = "COMMITTED"
    RELEASED = "RELEASED"
    EXPIRED = "EXPIRED"


class DeliveryFulfilmentStatus(StrEnum):
    """Home delivery execution statuses mapped to delivery_fulfilments.status."""

    PENDING = "PENDING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class DeliveryAttemptOutcome(StrEnum):
    """Per-dispatch delivery attempt statuses mapped to delivery_attempts.outcome."""

    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class CollectionFulfilmentStatus(StrEnum):
    """Click & Collect execution statuses mapped to collection_fulfilments.status."""

    STAGING = "STAGING"
    READY = "READY"
    COLLECTED = "COLLECTED"


class OrderModel(Base):
    """Authoritative order aggregate mapped to the orders table."""

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_number", name="uq_orders_order_number"),
        CheckConstraint(
            "fulfilment_type IN ('DELIVERY', 'COLLECTION')",
            name="fulfilment_type",
        ),
        CheckConstraint(
            "status IN ('PENDING_PAYMENT', 'CONFIRMED', 'PICKING', 'PACKED', "
            "'OUT_FOR_DELIVERY', 'DELIVERED', 'READY_FOR_COLLECTION', 'COLLECTED', "
            "'CANCELLED', 'PARTIALLY_REFUNDED')",
            name="status",
        ),
        CheckConstraint("subtotal_incl_vat >= 0", name="subtotal_incl_vat"),
        CheckConstraint("discount_amount >= 0", name="discount_amount"),
        CheckConstraint("loyalty_points_redeemed >= 0", name="loyalty_points_redeemed"),
        CheckConstraint("loyalty_discount_amount >= 0", name="loyalty_discount_amount"),
        CheckConstraint("delivery_fee_incl_vat >= 0", name="delivery_fee_incl_vat"),
        CheckConstraint("delivery_fee_vat >= 0", name="delivery_fee_vat"),
        CheckConstraint("deposit_total >= 0", name="deposit_total"),
        CheckConstraint("vat_total >= 0", name="vat_total"),
        CheckConstraint("total_amount >= 0", name="total_amount"),
        Index("ix_orders_customer_created", "customer_id", text("created_at DESC")),
        Index("ix_orders_status_slot", "status", "slot_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_number: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    slot_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("fulfilment_slots.id", ondelete="RESTRICT"),
        nullable=False,
    )
    promotion_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("promotions.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    fulfilment_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=OrderStatus.PENDING_PAYMENT.value,
    )
    subtotal_incl_vat: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    loyalty_points_redeemed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    loyalty_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    delivery_fee_incl_vat: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    delivery_fee_vat: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    deposit_total: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    vat_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    customer_notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OrderItemModel(Base):
    """Order line item with immutable price, VAT, discount, and DRS snapshots."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("pricing_unit IN ('UNIT', 'KG')", name="pricing_unit"),
        CheckConstraint("ordered_qty > 0", name="ordered_qty"),
        CheckConstraint("picked_qty IS NULL OR picked_qty >= 0", name="picked_qty"),
        CheckConstraint(
            "actual_weight_grams IS NULL OR actual_weight_grams >= 0",
            name="actual_weight_grams",
        ),
        CheckConstraint("unit_price_incl_vat >= 0", name="unit_price_incl_vat"),
        CheckConstraint("discount_allocated >= 0", name="discount_allocated"),
        CheckConstraint("vat_rate >= 0", name="vat_rate"),
        CheckConstraint("vat_amount >= 0", name="vat_amount"),
        CheckConstraint("deposit_amount >= 0", name="deposit_amount"),
        CheckConstraint("line_total >= 0", name="line_total"),
        CheckConstraint(
            "substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')",
            name="substitution_pref",
        ),
        CheckConstraint(
            "pick_status IN ('PENDING', 'PICKED', 'SUBSTITUTED', 'OUT_OF_STOCK')",
            name="pick_status",
        ),
        Index("ix_order_items_order_id", "order_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    sku_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    tax_category_code_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    pricing_unit: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PricingUnit.UNIT.value
    )
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    picked_qty: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True, default=None)
    actual_weight_grams: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    unit_price_incl_vat: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    discount_allocated: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    vat_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    deposit_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    substitution_pref: Mapped[str] = mapped_column(
        String(32), nullable=False, default=SubstitutionPreference.ALLOW_SIMILAR.value
    )
    pick_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PickStatus.PENDING.value,
        server_default=text("'PENDING'"),
    )


class StockReservationModel(Base):
    """Per-(order, product) inventory hold mapped to the stock_reservations table."""

    __tablename__ = "stock_reservations"
    __table_args__ = (
        UniqueConstraint(
            "order_id",
            "product_id",
            name="uq_stock_reservations_order_product",
        ),
        CheckConstraint("qty > 0", name="qty"),
        CheckConstraint(
            "status IN ('ACTIVE', 'COMMITTED', 'RELEASED', 'EXPIRED')",
            name="status",
        ),
        Index(
            "ix_stock_reservations_active_exp",
            "expires_at",
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=StockReservationStatus.ACTIVE.value,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OrderStatusHistoryModel(Base):
    """Append-only order transition log mapped to order_status_history."""

    __tablename__ = "order_status_history"
    __table_args__ = (Index("ix_order_status_history_order", "order_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DeliveryFulfilmentModel(Base):
    """Immutable delivery destination snapshot mapped to delivery_fulfilments."""

    __tablename__ = "delivery_fulfilments"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_delivery_fulfilments_order_id"),
        CheckConstraint(
            "status IN ('PENDING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'FAILED')",
            name="status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    recipient_name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    line_1: Mapped[str] = mapped_column(String(200), nullable=False)
    line_2: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    county: Mapped[str] = mapped_column(String(64), nullable=False)
    eircode: Mapped[str] = mapped_column(String(10), nullable=False)
    delivery_notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    driver_name: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DeliveryFulfilmentStatus.PENDING.value,
        server_default=text("'PENDING'"),
    )
    pii_masked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class CollectionFulfilmentModel(Base):
    """Click & Collect staging record mapped to collection_fulfilments."""

    __tablename__ = "collection_fulfilments"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_collection_fulfilments_order_id"),
        CheckConstraint(
            "status IN ('STAGING', 'READY', 'COLLECTED')",
            name="status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    pickup_code: Mapped[str] = mapped_column(String(12), nullable=False)
    staging_zone: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=CollectionFulfilmentStatus.STAGING.value,
        server_default=text("'STAGING'"),
    )
    ready_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    verified_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )


class SubstitutionRecordModel(Base):
    """Picker-approved item substitution and price-delta record."""

    __tablename__ = "substitution_records"
    __table_args__ = (
        UniqueConstraint("order_item_id", name="uq_substitution_records_order_item_id"),
        CheckConstraint("refund_delta_eur >= 0", name="refund_delta"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_item_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("order_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    original_product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    substitute_product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    substitute_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    original_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    substitute_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    refund_delta_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    picker_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DeliveryAttemptModel(Base):
    """Append-only delivery dispatch/outcome attempt mapped to delivery_attempts."""

    __tablename__ = "delivery_attempts"
    __table_args__ = (
        UniqueConstraint("order_id", "attempt_number", name="uq_delivery_attempts_order_attempt"),
        CheckConstraint("attempt_number > 0", name="attempt_number"),
        CheckConstraint(
            "outcome IN ('OUT_FOR_DELIVERY', 'DELIVERED', 'FAILED')",
            name="outcome",
        ),
        Index("ix_delivery_attempts_order_id", "order_id", "attempt_number"),
        Index(
            "uq_delivery_attempts_active_order",
            "order_id",
            unique=True,
            postgresql_where=text("outcome = 'OUT_FOR_DELIVERY'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    driver_name: Mapped[str] = mapped_column(String(120), nullable=False)
    outcome: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DeliveryAttemptOutcome.OUT_FOR_DELIVERY.value,
    )
    failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    dispatched_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    completed_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    dispatched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
