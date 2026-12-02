from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SubstitutionPreference(StrEnum):
    """Shopper default preference when an ordered item is out of stock."""

    ALLOW_SIMILAR = "ALLOW_SIMILAR"
    REFUND = "REFUND"


class CustomerProfileModel(Base):
    """Customer profile mapped to customer_profiles (1:1 with customer users)."""

    __tablename__ = "customer_profiles"
    __table_args__ = (
        CheckConstraint(
            "default_substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')",
            name="default_substitution_pref",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    default_substitution_pref: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SubstitutionPreference.ALLOW_SIMILAR.value,
        server_default=text("'ALLOW_SIMILAR'"),
    )
    marketing_opt_in: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    anonymized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
