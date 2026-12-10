"""SQLAlchemy ORM models for staged external catalogue enrichments and field decisions."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CatalogueEnrichmentModel(Base):
    """Staged external product enrichment awaiting field-level manager review."""

    __tablename__ = "catalogue_enrichments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'PARTIALLY_APPROVED', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'FAILED', 'RETRYING')",
            name="ck_catalogue_enrichments_status",
        ),
        CheckConstraint(
            "market_relevance IN ('IRISH_MARKET', 'UK_AND_COMMON_MARKET', "
            "'NON_IRISH_KNOWN', 'UNKNOWN')",
            name="ck_catalogue_enrichments_market_relevance",
        ),
        CheckConstraint("retry_count >= 0", name="ck_catalogue_enrichments_retry_count"),
        Index(
            "uq_catalogue_enrichments_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "uq_catalogue_enrichments_pending_product",
            "provider",
            "product_id",
            unique=True,
            postgresql_where=text("status = 'PENDING' AND product_id IS NOT NULL"),
        ),
        Index(
            "uq_catalogue_enrichments_pending_barcode",
            "provider",
            "barcode",
            unique=True,
            postgresql_where=text("status = 'PENDING' AND product_id IS NULL"),
        ),
        Index("ix_catalogue_enrichments_status_fetched", "status", "fetched_at"),
        Index("ix_catalogue_enrichments_product_status", "product_id", "status"),
        Index("ix_catalogue_enrichments_barcode", "barcode"),
        Index(
            "ix_catalogue_enrichments_raw_expires",
            "raw_snapshot_expires_at",
            postgresql_where=text("raw_snapshot IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    product_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_product_id: Mapped[str] = mapped_column(String(128), nullable=False)
    barcode: Mapped[str] = mapped_column(String(32), nullable=False)
    market_relevance: Mapped[str] = mapped_column(String(32), nullable=False)
    sales_markets_tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    source_countries_raw: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    product_origin_tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    manufacturing_places_raw: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    database_license: Mapped[str] = mapped_column(String(64), nullable=False)
    database_attribution: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    raw_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True, default=None)
    raw_snapshot_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    raw_snapshot_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    retry_claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    reviewed_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CatalogueEnrichmentFieldModel(Base):
    """Per-field comparison and review state linked to a CatalogueEnrichmentModel."""

    __tablename__ = "catalogue_enrichment_fields"
    __table_args__ = (
        UniqueConstraint(
            "enrichment_id",
            "field_name",
            name="uq_catalogue_enrichment_fields_name",
        ),
        CheckConstraint(
            "field_name IN ('name', 'brand', 'description', 'ingredients_text', "
            "'allergens', 'dietary_tags', 'nutrition_info', 'image')",
            name="ck_catalogue_enrichment_fields_field_name",
        ),
        CheckConstraint(
            "validation_status IN ('VALID', 'INVALID', 'MISSING', 'UNAVAILABLE')",
            name="ck_catalogue_enrichment_fields_validation_status",
        ),
        CheckConstraint(
            "review_status IN ('PENDING', 'APPROVED', 'REJECTED', 'INVALID')",
            name="ck_catalogue_enrichment_fields_review_status",
        ),
        Index("ix_catalogue_enrichment_fields_enrichment_status", "enrichment_id", "review_status"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    enrichment_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("catalogue_enrichments.id", ondelete="CASCADE"),
        nullable=False,
    )
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    existing_value: Mapped[Any] = mapped_column(JSONB, nullable=True, default=None)
    proposed_value: Mapped[Any] = mapped_column(JSONB, nullable=True, default=None)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_errors: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    review_status: Mapped[str] = mapped_column(String(32), nullable=False)
    field_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    reviewed_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
