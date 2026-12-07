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


class RefundRequestStatus(StrEnum):
    """Commercial refund claim and approval lifecycle states."""

    REQUESTED = "REQUESTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    APPROVED = "APPROVED"
    REFUNDED = "REFUNDED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class RefundReasonCode(StrEnum):
    """Structured commercial reason codes for customer and store refund requests."""

    MISSING_ITEM = "MISSING_ITEM"
    DAMAGED_OR_SPOILED = "DAMAGED_OR_SPOILED"
    WRONG_ITEM = "WRONG_ITEM"
    QUALITY_ISSUE = "QUALITY_ISSUE"
    LATE_DELIVERY = "LATE_DELIVERY"
    CHANGED_MIND = "CHANGED_MIND"
    OTHER = "OTHER"


class ReturnMethod(StrEnum):
    """Physical handover channels for returned items."""

    IN_STORE_DROP_OFF = "IN_STORE_DROP_OFF"
    DRIVER_PICKUP = "DRIVER_PICKUP"


class ReturnStatus(StrEnum):
    """Physical return reverse-logistics and inspection lifecycle states."""

    REQUESTED = "REQUESTED"
    AUTHORIZED = "AUTHORIZED"
    RECEIVED = "RECEIVED"
    INSPECTED = "INSPECTED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class RefundRequestModel(Base):
    """Customer/manager refund claim record mapped to refund_requests."""

    __tablename__ = "refund_requests"
    __table_args__ = (
        UniqueConstraint("request_number", name="uq_refund_requests_request_number"),
        UniqueConstraint("refund_id", name="uq_refund_requests_refund_id"),
        CheckConstraint(
            "status IN ('REQUESTED', 'UNDER_REVIEW', 'APPROVED', 'REFUNDED', 'REJECTED', "
            "'CANCELLED')",
            name="status",
        ),
        CheckConstraint(
            "reason_code IN ('MISSING_ITEM', 'DAMAGED_OR_SPOILED', 'WRONG_ITEM', "
            "'QUALITY_ISSUE', 'LATE_DELIVERY', 'CHANGED_MIND', 'OTHER')",
            name="reason_code",
        ),
        CheckConstraint("requested_amount > 0", name="requested_amount"),
        CheckConstraint("approved_amount IS NULL OR approved_amount > 0", name="approved_amount"),
        Index("ix_refund_requests_order_created", "order_id", text("created_at DESC")),
        Index("ix_refund_requests_status_created", "status", text("created_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    request_number: Mapped[str] = mapped_column(String(32), nullable=False)
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    requested_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=RefundRequestStatus.REQUESTED.value,
    )
    reason_code: Mapped[str] = mapped_column(String(40), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    requires_return: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    approved_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, default=None
    )
    refund_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("refunds.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    approval_idempotency_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, default=None
    )
    reviewed_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    approved_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    rejected_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    rejected_at: Mapped[datetime | None] = mapped_column(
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
    resolution_note: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RefundRequestItemModel(Base):
    """Optional itemized line breakdown associated with a RefundRequestModel."""

    __tablename__ = "refund_request_items"
    __table_args__ = (
        UniqueConstraint(
            "refund_request_id",
            "order_item_id",
            name="uq_refund_request_items_req_order_item",
        ),
        CheckConstraint("requested_qty > 0", name="requested_qty"),
        CheckConstraint("requested_amount > 0", name="requested_amount"),
        CheckConstraint("approved_amount IS NULL OR approved_amount >= 0", name="approved_amount"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    refund_request_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("refund_requests.id", ondelete="CASCADE"),
        nullable=False,
    )
    order_item_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("order_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    requested_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    approved_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, default=None
    )
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)


class ReturnRequestModel(Base):
    """Physical return authorization, receipt, and inspection header mapped to return_requests."""

    __tablename__ = "return_requests"
    __table_args__ = (
        UniqueConstraint("return_number", name="uq_return_requests_return_number"),
        CheckConstraint(
            "return_method IN ('IN_STORE_DROP_OFF', 'DRIVER_PICKUP')",
            name="return_method",
        ),
        CheckConstraint(
            "status IN ('REQUESTED', 'AUTHORIZED', 'RECEIVED', 'INSPECTED', 'REJECTED', "
            "'CANCELLED')",
            name="status",
        ),
        Index("ix_return_requests_order_created", "order_id", text("created_at DESC")),
        Index("ix_return_requests_status_created", "status", text("created_at DESC")),
        Index("ix_return_requests_refund_request_id", "refund_request_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    return_number: Mapped[str] = mapped_column(String(32), nullable=False)
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    refund_request_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("refund_requests.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    requested_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    return_method: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReturnMethod.IN_STORE_DROP_OFF.value,
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReturnStatus.REQUESTED.value,
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    receive_idempotency_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, default=None
    )
    inspect_idempotency_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, default=None
    )
    authorized_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    received_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    inspected_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    inspected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    rejected_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    rejected_at: Mapped[datetime | None] = mapped_column(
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
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    inspection_notes: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ReturnItemModel(Base):
    """Line-level requested, received, and inspected quantities mapped to return_items."""

    __tablename__ = "return_items"
    __table_args__ = (
        UniqueConstraint("return_id", "order_item_id", name="uq_return_items_return_order_item"),
        CheckConstraint(
            "pricing_unit_snapshot IN ('UNIT', 'KG')",
            name="pricing_unit_snapshot",
        ),
        CheckConstraint("requested_qty > 0", name="requested_qty"),
        CheckConstraint(
            "received_qty >= 0 AND received_qty <= requested_qty",
            name="received_qty",
        ),
        CheckConstraint("restockable_qty >= 0", name="restockable_qty"),
        CheckConstraint("damaged_qty >= 0", name="damaged_qty"),
        CheckConstraint("disposed_qty >= 0", name="disposed_qty"),
        CheckConstraint(
            "restockable_qty + damaged_qty + disposed_qty <= received_qty",
            name="inspection_le_received",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    return_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("return_requests.id", ondelete="CASCADE"),
        nullable=False,
    )
    order_item_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("order_items.id", ondelete="RESTRICT"),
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
    requested_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    received_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    restockable_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    damaged_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    disposed_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0.000")
    )
    inspection_note: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
