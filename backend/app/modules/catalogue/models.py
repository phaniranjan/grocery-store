from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PricingUnit(StrEnum):
    """Supported grocery pricing units (fixed pre-packed unit or estimated weight per kg)."""

    UNIT = "UNIT"
    KG = "KG"


class CategoryModel(Base):
    """Two-level product category hierarchy mapped to the categories table."""

    __tablename__ = "categories"
    __table_args__ = (CheckConstraint("parent_id <> id", name="no_self_parent"),)

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    parent_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(140), nullable=False, unique=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProductModel(Base):
    """Storefront grocery product master record mapped to the products table."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("pricing_unit IN ('UNIT', 'KG')", name="pricing_unit"),
        CheckConstraint(
            "estimated_weight_grams IS NULL OR estimated_weight_grams > 0",
            name="estimated_weight_grams",
        ),
        CheckConstraint("unit_price_incl_vat >= 0", name="unit_price_incl_vat"),
        CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= 0",
            name="compare_at_price",
        ),
        CheckConstraint("deposit_amount_eur >= 0", name="deposit_amount_eur"),
        Index("ix_products_category_active", "category_id", "is_active"),
        Index(
            "ix_products_barcode",
            "barcode",
            postgresql_where=text("barcode IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    category_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    tax_category_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("tax_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    barcode: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), nullable=False, unique=True)
    brand: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    description: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    pricing_unit: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PricingUnit.UNIT.value,
        server_default=text("'UNIT'"),
    )
    unit_display_label: Mapped[str] = mapped_column(String(64), nullable=False)
    estimated_weight_grams: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    unit_price_incl_vat: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    compare_at_price: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True, default=None
    )
    deposit_amount_eur: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    allergens: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'")
    )
    dietary_tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'")
    )
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    image_media_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "catalogue_media_assets.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_products_image_media_id_catalogue_media_assets",
        ),
        nullable=True,
        default=None,
    )
    is_age_restricted: Mapped[bool] = mapped_column(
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
    ingredients_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    nutrition_info: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True, default=None
    )


class CatalogueMediaAssetModel(Base):
    """Persistent media metadata and storage key pointing to binary storage provider objects."""

    __tablename__ = "catalogue_media_assets"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="ck_catalogue_media_assets_size_bytes"),
        Index("ix_catalogue_media_assets_product_id", "product_id"),
        Index("ix_catalogue_media_assets_created_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    product_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
    )
    storage_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    public_url: Mapped[str] = mapped_column(Text, nullable=False)
    uploaded_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source_provider: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    source_external_id: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    source_license: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    source_attribution: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)


class CatalogueMediaScanCheckpointModel(Base):
    """Persistent cursor checkpoints for resumable bounded media cleanup scans."""

    __tablename__ = "catalogue_media_scan_checkpoints"
    __table_args__ = (
        CheckConstraint(
            "scan_name IN ('orphan_media', 'missing_media')",
            name="ck_catalogue_media_scan_checkpoints_scan_name",
        ),
    )

    scan_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(512), nullable=False)
    cursor_after_key: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    cursor_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    cursor_asset_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, default=None
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


from app.modules.catalogue.enrichment.orm_models import (  # noqa: E402, F401
    CatalogueEnrichmentFieldModel,
    CatalogueEnrichmentModel,
)
