from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InventoryMovementReason(StrEnum):
    """Supported ledger reasons for inventory stock balance mutations."""

    RESTOCK = "RESTOCK"
    RETURN_RESTOCK = "RETURN_RESTOCK"
    STOCK_TAKE = "STOCK_TAKE"
    ORDER_COMMIT = "ORDER_COMMIT"
    ORDER_CANCEL = "ORDER_CANCEL"
    DAMAGE = "DAMAGE"
    EXPIRY = "EXPIRY"


MANUAL_INVENTORY_REASONS = frozenset(
    {
        InventoryMovementReason.RESTOCK,
        InventoryMovementReason.STOCK_TAKE,
        InventoryMovementReason.DAMAGE,
        InventoryMovementReason.EXPIRY,
    }
)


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


class InventoryMovementModel(Base):
    """Immutable stock movement ledger entry mapped to inventory_movements."""

    __tablename__ = "inventory_movements"
    __table_args__ = (
        CheckConstraint(
            "reason IN ('RESTOCK', 'RETURN_RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', "
            "'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')",
            name="reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    delta_qty: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, default=None
    )
    note: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
