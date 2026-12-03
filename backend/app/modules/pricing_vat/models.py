from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DeliveryVatMode(StrEnum):
    """Configurable Revenue Ireland VAT rule applied to home delivery charges."""

    STANDARD_23 = "STANDARD_23"
    PROPORTIONAL = "PROPORTIONAL"
    ZERO_OR_EXEMPT = "ZERO_OR_EXEMPT"


class VatRoundingMode(StrEnum):
    """Configurable VAT extraction rounding strategy."""

    LINE_LEVEL = "LINE_LEVEL"
    BUCKET_LEVEL = "BUCKET_LEVEL"


class TaxCategoryModel(Base):
    """Database-configured Irish VAT category mapped to the tax_categories table."""

    __tablename__ = "tax_categories"
    __table_args__ = (CheckConstraint("rate >= 0 AND rate <= 1", name="rate"),)

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class StoreSettingsModel(Base):
    """Singleton store commercial and tax configuration mapped to store_settings."""

    __tablename__ = "store_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("min_order_eur >= 0", name="min_order_eur"),
        CheckConstraint("delivery_fee_eur >= 0", name="delivery_fee_eur"),
        CheckConstraint(
            "free_delivery_threshold_eur IS NULL OR free_delivery_threshold_eur >= 0",
            name="free_delivery_threshold_eur",
        ),
        CheckConstraint("collection_fee_eur >= 0", name="collection_fee_eur"),
        CheckConstraint(
            "delivery_vat_mode IS NULL OR "
            "delivery_vat_mode IN ('STANDARD_23', 'PROPORTIONAL', 'ZERO_OR_EXEMPT')",
            name="delivery_vat_mode",
        ),
        CheckConstraint(
            "vat_rounding_mode IS NULL OR vat_rounding_mode IN ('LINE_LEVEL', 'BUCKET_LEVEL')",
            name="vat_rounding_mode",
        ),
        CheckConstraint(
            "tax_config_confirmed = FALSE OR "
            "(delivery_vat_mode IS NOT NULL AND vat_rounding_mode IS NOT NULL)",
            name="tax_confirmed",
        ),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        server_default=text("1"),
    )
    store_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
        default="Grocery Store",
    )
    min_order_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    delivery_fee_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    free_delivery_threshold_eur: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2),
        nullable=True,
        default=None,
    )
    collection_fee_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    delivery_vat_mode: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        default=None,
    )
    vat_rounding_mode: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        default=None,
    )
    tax_config_confirmed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    tax_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    allowed_eircode_prefixes: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=list,
        server_default=text("'{}'"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
