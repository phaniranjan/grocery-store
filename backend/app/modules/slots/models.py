from datetime import date, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class FulfilmentType(StrEnum):
    """Supported order fulfilment modes."""

    DELIVERY = "DELIVERY"
    COLLECTION = "COLLECTION"


class FulfilmentSlotModel(Base):
    """Delivery or Click & Collect time window mapped to fulfilment_slots."""

    __tablename__ = "fulfilment_slots"
    __table_args__ = (
        UniqueConstraint("slot_type", "starts_at", name="uq_slots_type_starts"),
        CheckConstraint(
            "slot_type IN ('DELIVERY', 'COLLECTION')",
            name="slot_type",
        ),
        CheckConstraint("max_orders > 0", name="max_orders"),
        CheckConstraint(
            "reserved_count >= 0 AND reserved_count <= max_orders",
            name="reserved_count",
        ),
        CheckConstraint(
            "ends_at > starts_at AND cutoff_at <= starts_at",
            name="window",
        ),
        Index(
            "ix_slots_date_type",
            "slot_date",
            "slot_type",
            postgresql_where=text("is_blocked = FALSE"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    slot_type: Mapped[str] = mapped_column(String(16), nullable=False)
    slot_date: Mapped[date] = mapped_column(Date, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cutoff_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    max_orders: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    is_blocked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
