from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InventoryItemModel(Base):
    """Per-product real-time stock quantities mapped to the inventory_items table."""

    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("on_hand_qty >= 0", name="on_hand_qty"),
        CheckConstraint(
            "reserved_qty >= 0 AND reserved_qty <= on_hand_qty",
            name="reserved_qty",
        ),
        CheckConstraint("low_stock_threshold >= 0", name="low_stock_threshold"),
    )

    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    on_hand_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    reserved_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    low_stock_threshold: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("5.000"), server_default=text("5")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
