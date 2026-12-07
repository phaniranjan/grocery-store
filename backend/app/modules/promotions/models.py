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


class DiscountType(StrEnum):
    """Supported promotional discount calculation modes."""

    PERCENTAGE = "PERCENTAGE"
    FIXED_AMOUNT = "FIXED_AMOUNT"


class PromotionLifecycleStatus(StrEnum):
    """Computed operational lifecycle state for a promotional code."""

    LIVE = "LIVE"
    SCHEDULED = "SCHEDULED"
    EXPIRED = "EXPIRED"
    EXHAUSTED = "EXHAUSTED"
    INACTIVE = "INACTIVE"


class PromotionModel(Base):
    """Promotional discount code configuration mapped to the promotions table."""

    __tablename__ = "promotions"
    __table_args__ = (
        UniqueConstraint("code", name="uq_promotions_code"),
        CheckConstraint(
            "discount_type IN ('PERCENTAGE', 'FIXED_AMOUNT')",
            name="discount_type",
        ),
        CheckConstraint("discount_value > 0", name="discount_value"),
        CheckConstraint("min_order_eur >= 0", name="min_order_eur"),
        CheckConstraint(
            "max_discount_eur IS NULL OR max_discount_eur > 0",
            name="max_discount_eur",
        ),
        CheckConstraint(
            "max_total_uses IS NULL OR max_total_uses > 0",
            name="max_total_uses",
        ),
        CheckConstraint("max_uses_per_customer > 0", name="max_uses_per_customer"),
        CheckConstraint("current_uses >= 0", name="current_uses"),
        CheckConstraint("ends_at > starts_at", name="dates"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    discount_type: Mapped[str] = mapped_column(String(16), nullable=False)
    discount_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    min_order_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    max_discount_eur: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, default=None
    )
    max_total_uses: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    max_uses_per_customer: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    current_uses: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class PromotionRedemptionModel(Base):
    """Per-order promotion redemption ledger mapped to the promotion_redemptions table."""

    __tablename__ = "promotion_redemptions"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_promotion_redemptions_order_id"),
        CheckConstraint("discount_applied_eur >= 0", name="discount_applied_eur"),
        Index("ix_promo_redemptions_promo_cust", "promotion_id", "customer_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    promotion_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("promotions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Database FK fk_promotion_redemptions_order_id_orders is enforced by PostgreSQL DDL;
    # ORM ForeignKey is omitted until the orders SQLAlchemy model is introduced.
    order_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    discount_applied_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
